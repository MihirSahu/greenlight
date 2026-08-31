class WorkflowUserActionRequiredError(RuntimeError):
    """An operator can correct external configuration and resume the same run."""


class WorkflowDeferredError(RuntimeError):
    """External work is still progressing; retry the checkpoint after a delay."""

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
