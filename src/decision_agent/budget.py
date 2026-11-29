import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic

INPUT_RATE = 150
OUTPUT_RATE = 600
MAX_OUTPUT = 900
RESERVE = 128_000 * INPUT_RATE + MAX_OUTPUT * OUTPUT_RATE
MODEL_PRICING = {
    "gpt-4o-mini": (150, 600, 128_000),
    "gpt-4o-mini-2024-07-18": (150, 600, 128_000),
    "gpt-6-luna": (100, 500, 1_050_000),
}
ALLOWED_MODELS = set(MODEL_PRICING)

def reservation_for(model_id: str) -> int:
    input_rate, output_rate, context = MODEL_PRICING[model_id]

    if model_id == "gpt-6-luna":
        input_rate = 250
        output_rate = 750

    return context * input_rate + MAX_OUTPUT * output_rate


def token_cost(model_id: str, input_tokens: int,
               output_tokens: int) -> int:

    input_rate, output_rate, _ = MODEL_PRICING[model_id]

    if model_id == "gpt-6-luna":
        # Conservative estimate allowing for cache writes.
        input_rate = 125

        if input_tokens > 272_000:
            input_rate = 250
            output_rate = 750

    return input_tokens * input_rate + output_tokens * output_rate

class BudgetExceeded(RuntimeError):
    pass


class BudgetGuard:
    def __init__(self, path, run_id, *, max_calls=6, run_limit=25_000_000,
                 total_limit=4_000_000_000, seconds=90):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.max_calls, self.run_limit, self.total_limit = max_calls, run_limit, total_limit
        self.deadline = monotonic() + seconds
        self.blocked = None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, amount INTEGER NOT NULL,
                status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
                model TEXT)''')

    def _stop(self, reason):
        self.blocked = reason
        raise BudgetExceeded(reason)

    def reserve(self, model_id="gpt-4o-mini"):
        if model_id not in ALLOWED_MODELS:
            self._stop("unsupported_model")

        reserve_amount = reservation_for(model_id)
        if self.blocked:
            raise BudgetExceeded(self.blocked)
        if monotonic() >= self.deadline:
            self._stop('run_deadline')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            count, cost = db.execute('SELECT COUNT(*), COALESCE(SUM(amount),0) FROM calls WHERE run_id=?', (self.run_id,)).fetchone()
            total = db.execute('SELECT COALESCE(SUM(amount),0) FROM calls').fetchone()[0]
            if count >= self.max_calls:
                self._stop('max_model_calls')
            if cost + reserve_amount > self.run_limit or total + reserve_amount > self.total_limit:
                self._stop('budget_reservation_exceeds_limit')
            return db.execute("INSERT INTO calls(run_id,amount,status) VALUES(?,?,'reserved')", (self.run_id, reserve_amount)).lastrowid

    def settle(self, call_id, response):

        usage = getattr(response, "usage", None)
        model = getattr(response, "model", None)

        a = getattr(usage, "prompt_tokens", None)
        b = getattr(usage, "completion_tokens", None)

        if model not in ALLOWED_MODELS:
            self._stop("unconfirmed_usage_or_model")

        _, _, max_context = MODEL_PRICING[model]

        if (
            type(a) is not int
            or type(b) is not int
            or not (0 <= a <= max_context)
            or not (0 <= b <= MAX_OUTPUT)
        ):
            self._stop("unconfirmed_usage_or_model")

        cost = token_cost(model, a, b)

        with closing(sqlite3.connect(self.path)) as db, db:

            db.execute(
                """
                UPDATE calls
                SET amount=?, status='settled',
                    input_tokens=?, output_tokens=?, model=?
                WHERE id=? AND run_id=?
                """,
                (cost, a, b, model, call_id, self.run_id)
            )
            
    def wrap(self, create):
        """Guard actual SDK completion calls, including framework retries."""
        def guarded_create(*args, **kwargs):
            if args or kwargs.get('model') not in ALLOWED_MODELS or kwargs.get('stream') or kwargs.get('n',1) != 1:
                self._stop('unsupported_completion_parameters')
            kwargs.pop('max_tokens', None)
            kwargs['max_completion_tokens'] = MAX_OUTPUT
            kwargs['store'] = False
            kwargs['n'] = 1
            # Set only when tools exist; otherwise final synthesis may reject it.
            if kwargs.get('tools'):
                kwargs['parallel_tool_calls'] = False
            else:
                kwargs.pop('parallel_tool_calls', None)
            if kwargs["model"].startswith("gpt-6-luna"):
                kwargs["reasoning_effort"] = "none"
                kwargs.pop("stop", None)

            kwargs["service_tier"] = "default"

            call_id = self.reserve(kwargs["model"])
            try:
                response = create(**kwargs)
            except Exception:
                # A timeout or unknown failure can still be billable.
                self.blocked = 'api_error_usage_uncertain'
                raise
            self.settle(call_id,response)
            return response
        return guarded_create

    def report(self):
        with closing(sqlite3.connect(self.path)) as db:
            count,a,b,settled,reserved = db.execute('''SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0),
                COALESCE(SUM(CASE WHEN status='settled' THEN amount ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN status='reserved' THEN amount ELSE 0 END),0)
                FROM calls WHERE run_id=?''',(self.run_id,)).fetchone()
            total = db.execute('SELECT COALESCE(SUM(amount),0) FROM calls').fetchone()[0]
        return {"model_calls": count,"input_tokens": a,"output_tokens": b,"estimated_cost_usd": settled/1e9,
                    "uncertain_reserve_usd": reserved/1e9,"ledger_total_usd": total/1e9,"stop_reason": self.blocked}
