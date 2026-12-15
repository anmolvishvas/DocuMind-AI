"""Domain exception hierarchy (see docs/RULES.md section 2.3)."""


class DocuMindException(Exception):
    """Base exception for all domain errors."""

    status_code = 500

    def __init__(self, message: str, code: str = "INTERNAL_ERROR") -> None:
        self.message = message
        self.code = code
        super().__init__(self.message)


class DocumentParsingError(DocuMindException):
    """Raised when an uploaded document cannot be parsed."""

    status_code = 422


class EndpointNotFoundError(DocuMindException):
    """Raised when a requested API endpoint is absent from the catalog."""

    status_code = 404


class ResponseNotDocumentedError(DocuMindException):
    """Raised when an endpoint documents no response for the requested status code.

    ``documented`` lists the status codes the endpoint does document (as declared).
    """

    status_code = 404

    def __init__(
        self,
        message: str,
        documented: tuple[str, ...] = (),
        code: str = "STATUS_CODE_NOT_DOCUMENTED",
    ) -> None:
        super().__init__(message, code)
        self.documented = documented


class DocumentNotFoundError(DocuMindException):
    """Raised when a referenced document does not exist."""

    status_code = 404


class PersistenceError(DocuMindException):
    """Raised when the database rejects a write; the underlying error is chained, not exposed."""

    status_code = 500

    def __init__(self, message: str, code: str = "PERSISTENCE_ERROR") -> None:
        super().__init__(message, code)


class InvalidUploadError(DocuMindException):
    """Raised when an uploaded file fails extension, MIME, or content validation."""

    status_code = 400

    def __init__(self, message: str, code: str = "INVALID_UPLOAD") -> None:
        super().__init__(message, code)


class FileTooLargeError(InvalidUploadError):
    """Raised when an uploaded file exceeds the configured size limit."""

    status_code = 413

    def __init__(self, message: str) -> None:
        super().__init__(message, "FILE_TOO_LARGE")


class ChunkingError(DocuMindException):
    """Raised when chunking cannot run: invalid size settings or an unavailable tokenizer."""

    status_code = 500

    def __init__(self, message: str, code: str = "CHUNKING_ERROR") -> None:
        super().__init__(message, code)


class EmbeddingError(DocuMindException):
    """Raised when embeddings cannot be generated: invalid input, provider error or bad response.

    The provider's own error is chained, never copied into the message.
    """

    status_code = 502

    def __init__(self, message: str, code: str = "EMBEDDING_ERROR") -> None:
        super().__init__(message, code)


class RetrievalError(DocuMindException):
    """Raised when a vector search is given invalid input (project, query, top_k, embedding)."""

    status_code = 400

    def __init__(self, message: str, code: str = "RETRIEVAL_ERROR") -> None:
        super().__init__(message, code)


class EmbeddingRateLimitError(EmbeddingError):
    """Raised when the embedding provider keeps rate limiting after all retries."""

    status_code = 503

    def __init__(self, message: str, code: str = "EMBEDDING_RATE_LIMITED") -> None:
        super().__init__(message, code)


class LLMError(DocuMindException):
    """Raised when a chat completion fails: provider error, bad configuration or bad response.

    The provider's own error is chained, never copied into the message.
    """

    status_code = 502

    def __init__(self, message: str, code: str = "LLM_ERROR") -> None:
        super().__init__(message, code)


class LLMRateLimitError(LLMError):
    """Raised when the chat provider rate limits the request or the quota is exhausted."""

    status_code = 503

    def __init__(self, message: str, code: str = "LLM_RATE_LIMITED") -> None:
        super().__init__(message, code)


class LLMUnavailableError(LLMError):
    """Raised when the chat provider cannot be reached (connection failure or timeout)."""

    status_code = 503

    def __init__(self, message: str, code: str = "LLM_UNAVAILABLE") -> None:
        super().__init__(message, code)


class ProjectNotFoundError(DocuMindException):
    """Raised when a referenced project does not exist."""

    status_code = 404

    def __init__(
        self, message: str = "Project not found.", code: str = "PROJECT_NOT_FOUND"
    ) -> None:
        super().__init__(message, code)


class PromptTooLargeError(DocuMindException):
    """Raised when the prompt cannot be made to fit the configured token budget."""

    status_code = 422

    def __init__(self, message: str, code: str = "PROMPT_TOO_LARGE") -> None:
        super().__init__(message, code)


class TokenizerError(DocuMindException):
    """Raised when no tokenizer is available for the chat model, so prompts cannot be sized."""

    status_code = 500

    def __init__(self, message: str, code: str = "TOKENIZER_UNAVAILABLE") -> None:
        super().__init__(message, code)


class IngestionError(DocuMindException):
    """Raised when a document cannot be ingested for a reason other than parsing or embedding.

    Examples: the staged file is gone, or the document holds no indexable content.
    """

    status_code = 422

    def __init__(self, message: str, code: str = "INGESTION_FAILED") -> None:
        super().__init__(message, code)


class DuplicateDocumentError(DocuMindException):
    """Raised when a project already holds the uploaded file, by filename or by content."""

    status_code = 409

    def __init__(
        self,
        message: str = "A document with this filename already exists in the project.",
        code: str = "DOCUMENT_ALREADY_EXISTS",
    ) -> None:
        super().__init__(message, code)


class ChunkNotFoundError(DocuMindException):
    """Raised when a chunk does not exist in the given project."""

    status_code = 404

    def __init__(
        self, message: str = "Chunk not found in this project.", code: str = "CHUNK_NOT_FOUND"
    ) -> None:
        super().__init__(message, code)
