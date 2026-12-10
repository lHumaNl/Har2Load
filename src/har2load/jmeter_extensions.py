"""JMeter declaration presence, independent of source text or target readiness."""

from har2load.extension_runtime import declarations
from har2load.runtime_types import RuntimePlan


def enabled(plan: RuntimePlan) -> bool:
    return bool(declarations(plan, "jmeter", "blocks") or declarations(plan, "jmeter", "helpers"))
