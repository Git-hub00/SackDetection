"""Camera worker supervisor.

Spawns one isolated process per enabled camera (crash containment, TDD §1)
and restarts children that die. Stub until SAC-12 delivers the real pipeline.
"""

from app.services._stub import run_stub

if __name__ == "__main__":
    run_stub("camera-workers", replaced_by="SAC-12")
