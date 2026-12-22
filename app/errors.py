class DomainError(Exception):
    """An expected refusal. REST turns it into a 4xx, MCP into an isError result."""

    def __init__(self, code: str, message: str, status: int = 409, **details):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def as_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.details}}
