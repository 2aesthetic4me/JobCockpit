"""Exception classes for the storage layer."""
from __future__ import annotations

from collections.abc import Sequence


class RepositoryError(Exception):
    """Base exception for repository-related errors."""

    def __init__(self, message: str, details: str | None = None) -> None:
        """Initialize repository error with message and optional details.

        Args:
            message: Human-readable error message.
            details: Optional technical details or context.
        """
        super().__init__(message)
        self.message = message
        self.details = details


class EntityNotFoundError(RepositoryError):
    """Raised when an entity cannot be found in the repository."""

    def __init__(self, entity_type: str, entity_id: int | str) -> None:
        """Initialize entity not found error.

        Args:
            entity_type: Type of the missing entity (e.g., 'Application', 'Company').
            entity_id: ID of the missing entity.
        """
        self.entity_type = entity_type
        self.entity_id = entity_id
        message = f"{entity_type} with ID {entity_id} not found"
        super().__init__(message)


class DuplicateEntityError(RepositoryError):
    """Raised when attempting to create a duplicate entity."""

    def __init__(self, entity_type: str, identifier: str) -> None:
        """Initialize duplicate entity error.

        Args:
            entity_type: Type of the duplicate entity.
            identifier: Unique identifier that caused the duplicate.
        """
        self.entity_type = entity_type
        self.identifier = identifier
        message = f"{entity_type} with identifier '{identifier}' already exists"
        super().__init__(message)


class IntegrityError(RepositoryError):
    """Raised when database integrity constraint is violated."""

    def __init__(self, message: str, details: str | None = None) -> None:
        """Initialize integrity error.

        Args:
            message: Description of the integrity violation.
            details: Optional technical details or context.
        """
        super().__init__(message, details)


class SchemaError(RepositoryError):
    """Raised when the database schema deviates from the expected layout."""

    def __init__(
        self,
        message: str,
        missing_objects: Sequence[str] | None = None,
    ) -> None:
        """Initialize schema error.

        Args:
            message: Human-readable description of the schema deviation,
                including the names of the missing objects.
            missing_objects: Names of missing tables ('table') or required
                columns ('table.column').
        """
        super().__init__(message)
        self.missing_objects: tuple[str, ...] = tuple(missing_objects or ())

