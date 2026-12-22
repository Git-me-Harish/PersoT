"""Wait for a single gateway review and resume the bound operation."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn(name="orbit.approval.wait.v1")
class ApprovalWait:
    @workflow.run
    async def run(self, decision_id: str) -> str:
        deadline = workflow.info().start_time + timedelta(minutes=5)
        while (left := deadline - workflow.now()) > timedelta():
            status: str = await workflow.execute_activity(
                "orbit.approval.resume.v1",
                decision_id,
                result_type=str,
                schedule_to_close_timeout=left,
                start_to_close_timeout=min(left, timedelta(seconds=30)),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            if status != "pending":
                return status
            await workflow.sleep(timedelta(seconds=1))
        return "expired"
