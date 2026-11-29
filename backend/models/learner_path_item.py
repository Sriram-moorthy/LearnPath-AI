from sqlalchemy import (
    Boolean, CheckConstraint, ForeignKey, Integer, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db import Base


class LearnerPathItem(Base):
    __tablename__ = "learner_path_items"
    __table_args__ = (
        UniqueConstraint(
            "path_id", "module_id", name="uq_learner_path_items_path_module"
        ),
        UniqueConstraint(
            "path_id", "position", name="uq_learner_path_items_path_position"
        ),
        CheckConstraint(
            "(is_skipped AND position IS NULL) "
            "OR (NOT is_skipped AND position IS NOT NULL AND position >= 1)",
            name="skip_position",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    path_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("learner_paths.id"), nullable=False
    )
    module_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("modules.id"), nullable=False
    )
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_skipped: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
