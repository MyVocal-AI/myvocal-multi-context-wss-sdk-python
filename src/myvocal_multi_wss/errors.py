class SdkError(Exception):
    """Base error for the MyVocal Multi-Context WSS SDK."""


class ValidationError(SdkError, ValueError):
    """A local option or message failed SDK contract validation."""


class StateError(SdkError):
    """The requested operation is invalid for the current client state."""


class ProtocolError(SdkError):
    """The server returned a terminal protocol error."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        context_id: str | None = None,
    ) -> None:
        self.code = code
        self.context_id = context_id
        super().__init__(f"{code}: {message}" if message else code)


class TransportError(SdkError):
    """The WebSocket transport failed."""

