"""loadid: recognize which household devices are running from MATE3 load power.

Pipeline: :mod:`mate3` reads SD-card logs or Data Stream captures and computes
AC load power; :mod:`segment` splits it into steady plateaus; :mod:`disaggregate`
searches for the most likely combination of inventory devices behind each
plateau; :mod:`sumo_out` states the result in SUO-KIF using the vocabulary of
kif/EnergySystems.kif section 10.  Device power profiles come from
data/appliance_load_profiles.json.
"""

__all__ = ["mate3", "profiles", "segment", "disaggregate", "sumo_out", "simulate"]
