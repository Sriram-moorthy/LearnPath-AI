"""Learner profile repository."""

from __future__ import annotations

from sqlalchemy.orm import Session

from backend.models.learner_profile import LearnerProfile


class LearnerProfileRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, *, user_id: int, job_title: str | None) -> LearnerProfile:
        profile = LearnerProfile(user_id=user_id, job_title=job_title)
        self.db.add(profile)
        self.db.flush()
        return profile
