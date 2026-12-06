"""Pure scoring function for onboarding assessments."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoringInput:
    question_id: int
    skill_tag: str
    points: int
    correct_option: str


@dataclass(frozen=True)
class ScoringResult:
    total_score: int
    skill_scores: dict[str, int]


def _half_up(earned: int, possible: int) -> int:
    """Half-up rounding without Python's round() (which rounds half to even).

    Formula: (200 * earned + possible) // (2 * possible)
    Example: 1/8 -> (200 + 8) // 16 = 208 // 16 = 13 (not 12).
    """
    if possible == 0:
        return 0
    return (200 * earned + possible) // (2 * possible)


def compute_scores(
    questions: list[ScoringInput],
    answers: dict[int, str | None],
) -> ScoringResult:
    """Compute skill_scores and total_score from questions and submitted answers.

    answers: {question_id -> selected_option (None = skipped/incorrect)}.
    Returns integer percent scores 0-100 for every skill tag present.
    """
    if not questions:
        return ScoringResult(total_score=0, skill_scores={})

    tags = sorted({q.skill_tag for q in questions})
    earned_per_tag: dict[str, int] = {t: 0 for t in tags}
    possible_per_tag: dict[str, int] = {t: 0 for t in tags}
    total_earned = 0
    total_possible = 0

    for q in questions:
        possible_per_tag[q.skill_tag] += q.points
        total_possible += q.points
        selected = answers.get(q.question_id)
        if selected is not None and selected == q.correct_option:
            earned_per_tag[q.skill_tag] += q.points
            total_earned += q.points

    skill_scores = {
        tag: _half_up(earned_per_tag[tag], possible_per_tag[tag])
        for tag in tags
    }
    return ScoringResult(
        total_score=_half_up(total_earned, total_possible),
        skill_scores=skill_scores,
    )
