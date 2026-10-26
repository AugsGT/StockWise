"""Made-up retail history for evaluating the system. Never store data.

Everything is created through the normal services with the clock set to past days, so
every business rule and database constraint applies. See `generate_retail_data`.
"""

# Part of every run record: the same seed and settings only repeat within one version.
GENERATOR_VERSION = "1"
