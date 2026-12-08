"""Daemon tick steps (R11632): instance lifecycle -- 1. observe (turns ended, resident health, plan limits),
2. status files, 6. stopping paused instances. A mixin of core.Tick sharing its state; helpers and constants
from core_lib, never from core."""


class LifecycleSteps:
    pass
