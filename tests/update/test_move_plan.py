"""Which folder moves, and why one is left, judged from what lies at the paths."""
import pytest

from agent_platform.update._internal import move_plan
from agent_platform.update._internal.move_plan import CHECKOUT, FOLDER, LINK, NOTHING, OTHER, Spot, Spots


def _at(path: str, checkout: str = NOTHING, worktrees: str = NOTHING, leads_to: str = "") -> Spots:
    return Spots(Spot(path, checkout, leads_to), Spot(f"{path}.worktrees", worktrees))


def test_a_checkout_only_at_an_old_path_moves_and_is_found_there() -> None:
    target, olds = _at("new"), (_at("old", CHECKOUT, FOLDER),)
    assert move_plan.judge(target, olds) == move_plan.Verdict(source="old")
    assert move_plan.sits_at(target, olds) == "old"


def test_with_checkouts_at_both_paths_the_old_one_stays_in_use() -> None:
    assert move_plan.sits_at(_at("new", CHECKOUT), (_at("old", CHECKOUT),)) == "old"


def test_a_link_back_to_the_old_path_is_moved_over() -> None:
    assert move_plan.judge(_at("new", LINK, leads_to="old"), (_at("old", CHECKOUT),)).source == "old"


@pytest.mark.parametrize("olds", [(), (_at("old"),), (_at("old", LINK, leads_to="new"),), (_at("old", FOLDER),)])
def test_without_a_real_checkout_at_an_old_path_nothing_moves(olds: tuple[Spots, ...]) -> None:
    assert move_plan.judge(_at("new"), olds) == move_plan.Verdict()
    assert move_plan.sits_at(_at("new"), olds) == "new"


@pytest.mark.parametrize("target, olds, why", [
    (_at("new", CHECKOUT), (_at("old", CHECKOUT),), "both old and new are real checkouts"),
    (_at("new"), (_at("a", CHECKOUT), _at("b", CHECKOUT)), "a and b are all real checkouts"),
    (_at("new", FOLDER), (_at("old", CHECKOUT),), "both old and new are real folders"),
    (_at("new", OTHER), (_at("old", CHECKOUT),), "new is not a folder"),
    (_at("new", LINK, leads_to="other"), (_at("old", CHECKOUT),), "new is a link to other"),
    (_at("new", worktrees=FOLDER), (_at("old", CHECKOUT, FOLDER),),
     "both old.worktrees and new.worktrees are real folders"),
])
def test_anything_else_in_the_way_blocks_the_move(target: Spots, olds: tuple[Spots, ...], why: str) -> None:
    assert move_plan.judge(target, olds) == move_plan.Verdict(blocked=why)
