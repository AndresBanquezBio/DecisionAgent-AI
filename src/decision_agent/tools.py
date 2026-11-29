import json

from smolagents import tool

from .analytics import analyze_trends_payload, detect_anomalies_payload
from .catalog import catalog_payload
from .metrics import query_metrics_payload


@tool
def get_catalog(topic: str = 'all') -> str:
    """Discover the available business metrics, their definitions, units, time basis and compatible dimensions before choosing analytical queries. Returns JSON metadata, not computed values. Use query_metrics for actual numbers.

    Args:
        topic: Select all, finance, operations or distribution. Defaults to all. (choices: ["all", "finance", "operations", "distribution"])
    """
    return json.dumps(catalog_payload(topic), ensure_ascii=False, separators=(',', ':'))


@tool
def query_metrics(metrics: list[str], period: dict, group_by: list[str], filters: dict, limit: int = 20) -> str:
    """Calculate actual financial and operational metrics from the read-only SQLite dataset. Use for totals, grouped comparisons, balances and rates. For coverage of commitments (cobertura de compromisos), use commitment_coverage, NOT pending_disbursement alone. Request cash_balance and pending_disbursement alongside it to explain the ratio. Use get_catalog to discover supported combinations. Returns JSON rows with metric, value, unit, sample size and evidence ID; never infer values when null. Cash and pending balances are cumulative as of the exclusive end date, not sums of monthly balances.

    Args:
        metrics: One to three distinct metric IDs: requested_amount, approved_amount, disbursed_amount, inflow_amount, cash_balance, pending_disbursement, commitment_coverage, approval_time_days, rejection_rate.
        period: Object with exactly start and end, both YYYY-MM-DD. Start inclusive, end exclusive; within dataset coverage.
        group_by: Zero to two distinct dimensions: organization, source, month. Use [] for totals. Cash, inflows and commitment coverage cannot group by organization.
        filters: Object with optional organization and source keys, each an ID string or list of IDs, e.g. {"source":"F01"}. Use {} for no extra filters. Cannot expand permissions. Cash, inflows and commitment coverage cannot filter by organization.
        limit: Maximum result rows from 1 to 20, default 20. Rows are ordered by group and metric, not ranked. Narrow filters if truncated.
    """
    return json.dumps(query_metrics_payload(metrics, period, group_by, filters, limit),
                      ensure_ascii=False, separators=(',', ':'), allow_nan=False)


@tool
def analyze_trends(metric: str, period: dict, granularity: str, filters: dict, comparison_period: dict | None = None) -> str:
    """Analyze the temporal evolution of one business metric and compare two periods. Returns JSON observations and evidence, with absolute and relative change when supported. Uses calendar buckets and recomputes averages, rates and snapshots from source data. Does not establish causality or statistical significance.

    Args:
        metric: One metric ID from get_catalog, e.g. approval_time_days or inflow_amount.
        period: Object with start and end as YYYY-MM-DD strings; start inclusive, end exclusive, within dataset coverage.
        granularity: Calendar grouping: month, quarter or semester. (choices: ["month", "quarter", "semester"])
        filters: Object with optional organization and source IDs or lists of IDs; use {} for no extra filters. Cash, inflows and commitment coverage cannot filter by organization.
        comparison_period: Optional reference interval with start and end dates, or null. If omitted, compare first and last complete buckets; otherwise compare entire current period against reference. Relative change is null if baseline is zero.
    """
    return json.dumps(analyze_trends_payload(metric, period, granularity, filters, comparison_period),
                      ensure_ascii=False, separators=(',', ':'), allow_nan=False)


@tool
def detect_anomalies(metric: str, period: dict, group_by: list[str], filters: dict) -> str:
    """Flag unusual aggregate metric values using Tukey 1.5 IQR fences, with evidence and sample sizes. Use for exploratory outlier detection, preferably across at least eight complete months. Returns insufficient_data for fewer than eight non-null observations, partial months or zero IQR. No flag does not prove normality; a flag does not prove fraud or causation.

    Args:
        metric: One metric ID from get_catalog, e.g. disbursed_amount or approval_time_days.
        period: Object with start and end as YYYY-MM-DD strings; start inclusive, end exclusive, within coverage.
        group_by: List containing exactly one dimension: month, organization or source. Prefer ["month"] because this dataset has only four organizations and three sources.
        filters: Object with optional organization and source IDs or lists of IDs; use {} for no extra filters. Cash, inflows and commitment coverage cannot filter by organization.
    """
    return json.dumps(detect_anomalies_payload(metric, period, group_by, filters),
                      ensure_ascii=False, separators=(',', ':'), allow_nan=False)
