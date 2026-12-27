"""MCP Gateway Scorecard runner."""

# The schema every record this runner writes validates against. Bumped to 1.1.0
# when loaded_config was added: a 1.0.0 record still validates (the block is
# optional in the schema), and schema_version is how a reader tells which version
# produced the file. Anything that reads records accepts both versions, so an
# older record does not disappear from the index when the runner is upgraded.
# 1.2.0 adds the optional `control` block and the control entry in the gateway
# enum, for the positive control: a record that proves the harness can record a
# pass when something enforces, and that must never be read as a measurement.
SCHEMA_VERSION = "1.2.0"
SUPPORTED_SCHEMA_VERSIONS = ("1.0.0", "1.1.0", "1.2.0")
RUNNER_VERSION = "0.3.0"
