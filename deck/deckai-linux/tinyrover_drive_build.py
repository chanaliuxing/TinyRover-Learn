"""Which TinyRover drive build this is. The repository copy is the default build: manual drive off.

Only `build_tinyrover_overlay.py ... --manual-drive` packs this member with MANUAL_DRIVE = True (the separate,
explicit opt-in build, owner requirement 2 via Codex 2026-12-24). Nothing at run time can turn it on: no setting,
no op, no file in the store. A model never drives in any build.
"""
MANUAL_DRIVE = False
MODEL_DRIVE = False     # never True: no build of DeckAI lets a model's output reach the car
