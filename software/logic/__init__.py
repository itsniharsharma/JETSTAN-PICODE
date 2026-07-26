"""Pure calculation functions turning raw sensor samples into SoC/SoH/RUL.

These are deliberately simplified placeholder formulas (Coulomb counting
for SoC, a linear capacity-fade model for SoH/RUL) - accurate enough to
prove the pipeline end-to-end, not a real battery model. Swap the math
inside calculations.py later without touching anything else.
"""
