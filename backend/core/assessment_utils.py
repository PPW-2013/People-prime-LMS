"""
Assessment scoring utilities for People Prime LMS.
Enforces dynamic assessment passing thresholds and completion gate policies.
"""

import math


def get_minimum_passing_score(total_questions: int, passing_ratio: float = 0.5) -> int:
    """
    Calculates the minimum number of correct answers required to pass an assessment.
    Default rule (regular LMS modules):
        minimum_correct_answers = math.ceil(total_questions * 0.5)
    BD Desk modules pass passing_ratio=0.8 (8/10 = PASS, 0-7/10 = FAIL).
    Returns 0 if total_questions <= 0.
    """
    try:
        tot = int(total_questions)
    except (ValueError, TypeError):
        return 0

    if tot <= 0:
        return 0

    return math.ceil(tot * float(passing_ratio))


def is_assessment_passed(score, total_questions: int, passing_ratio: float = 0.5, *, graded_result=None) -> bool:
    """
    Determines whether an attempt score meets or exceeds the required passing threshold.
    Returns False if score is None or total_questions <= 0.
    """
    if score is None:
        return False

    if graded_result is not None:
        return graded_result
    min_score = get_minimum_passing_score(total_questions, passing_ratio=passing_ratio)
    if min_score <= 0:
        return False

    try:
        return float(score) >= float(min_score)
    except (ValueError, TypeError):
        return False
