class RouterError(Exception):
    status_code = 503
    code = "router_error"


class NoEligibleModelError(RouterError):
    status_code = 422
    code = "no_eligible_model"


class AllModelsFailedError(RouterError):
    status_code = 503
    code = "all_models_failed"


class InfrastructureError(RouterError):
    status_code = 503
    code = "infrastructure_unavailable"


class GatewayError(Exception):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable
