import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.decision_agent.budget import RESERVE, BudgetExceeded, BudgetGuard


def response(a=15,b=4):
    return SimpleNamespace(model='gpt-4o-mini-2024-07-18',usage=SimpleNamespace(prompt_tokens=a,completion_tokens=b))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'budget.sqlite'

    def test_settles_and_caps(self):
        guard=BudgetGuard(self.path,'a',max_calls=2)
        seen=[]
        def create(**kwargs):
            seen.append(kwargs)
            return response()
        f=guard.wrap(create)
        f(model='gpt-4o-mini',tools=[{}],max_tokens=10000)
        f(model='gpt-4o-mini')
        with self.assertRaises(BudgetExceeded):
            f(model='gpt-4o-mini')
        self.assertEqual(len(seen),2)
        self.assertEqual(seen[0]['max_completion_tokens'],900)
        self.assertFalse(seen[0]['parallel_tool_calls'])
        self.assertNotIn('max_tokens',seen[0])
        self.assertNotIn('parallel_tool_calls',seen[1])
        self.assertAlmostEqual(guard.report()['estimated_cost_usd'],0.0000093)

    def test_uncertain_keeps_reserve_and_stops(self):
        guard=BudgetGuard(self.path,'a')
        def fail(**kwargs):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            guard.wrap(fail)(model='gpt-4o-mini')
        self.assertEqual(guard.report()['uncertain_reserve_usd'],RESERVE/1e9)
        with self.assertRaises(BudgetExceeded):
            guard.wrap(lambda **kw:response())(model='gpt-4o-mini')

    def test_global_limit_persistent(self):
        first=BudgetGuard(self.path,'a',total_limit=RESERVE)
        first.wrap(lambda **kw:response())(model='gpt-4o-mini')
        second=BudgetGuard(self.path,'b',total_limit=RESERVE)
        with self.assertRaises(BudgetExceeded):
            second.reserve()
        self.assertEqual(second.report()['model_calls'],0)

    def test_rejects_other_models_before_call(self):
        guard=BudgetGuard(self.path,'a')
        with self.assertRaises(BudgetExceeded):
            guard.wrap(lambda **kw:self.fail('network call'))(model='gpt-4o')
        self.assertEqual(guard.report()['model_calls'],0)

    def test_missing_usage(self):
        guard=BudgetGuard(self.path,'a')
        with self.assertRaises(BudgetExceeded):
            guard.wrap(lambda **kw:SimpleNamespace(model='gpt-4o-mini'))(model='gpt-4o-mini')
        self.assertEqual(guard.report()['uncertain_reserve_usd'],RESERVE/1e9)

    def test_deadline(self):
        guard=BudgetGuard(self.path,'a',seconds=0)
        with self.assertRaises(BudgetExceeded):
            guard.reserve()
        self.assertEqual(guard.report()['model_calls'],0)
