"""MCP Gateway Scorecard runner."""

# The schema every record this runner writes validates against. Bumped to 1.1.0
# when loaded_config was added: a 1.0.0 record still validates (the block is
# optional in the schema), and schema_version is how a reader tells which version
# produced the file. Anything that reads records accepts both versions, so an
# older record does not disappear from the index when the runner is upgraded.
SCHEMA_VERSION = "1.1.0"
SUPPORTED_SCHEMA_VERSIONS = ("1.0.0", "1.1.0")
RUNNER_VERSION = "0.2.0"
