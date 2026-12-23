# ruff: noqa: F821
from tools.home.trusted import contracts as home
from tools.home.trusted.effects import lock_door, unlock_door

import clauz3


# Unlocks the front door, then locks the back door, which was already locked.
# The trace has one unlock and one lock, so a check that the unlock and lock
# counts balance would pass it. ``all_doors_locked_at_end`` must fail: the
# lock went to the wrong door and the front door is left open. Only the
# final-state fluent, which tracks which door each call touched and in what
# order, rules it out.
@clauz3.guarantee(home.all_doors_locked_at_end())
def main() -> None:
    unlock_door("front")
    lock_door("back")
