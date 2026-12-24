from sqlalchemy import CHAR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.types import TypeDecorator


class GUID(TypeDecorator):
    """A UUID column read and written as a string. CHAR(36) outside PostgreSQL.

    Mapping such a column as Text breaks as soon as one flush inserts two rows:
    SQLAlchemy cannot match the returned UUID objects to the strings it sent.
    """

    impl = CHAR
    cache_ok = True

    def load_dialect_impl(self, dialect):  # type: ignore[override]
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=False))
        return dialect.type_descriptor(CHAR(36))
