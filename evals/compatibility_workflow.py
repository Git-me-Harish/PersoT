from temporalio import workflow


@workflow.defn
class CompatibilityWorkflow:
    @workflow.run
    async def run(self, message: str) -> str:
        return message
