"""Infrastructure adapters: real hardware and its swappable simulated
counterpart, behind the same interface application code depends on.

New package, added alongside the existing feature packages (``soc/``,
``soh/``, ``arduino_updates/``, ``deployment/``, ``sensors/``) rather
than absorbing them - see ``software.deployment``'s own docstring for
why: ``jetstan-agent`` imports ``from software.deployment import
run_deployment_dag`` directly, a real cross-repo contract, so that
package (and the others reachable from it - ``arduino_updates``,
``sensors``) stay at their current import paths. This package holds
only what's genuinely new: the hardware Protocol boundary.
"""
