"""Cache variables that require a single writer across independent build processes."""

# NuGet takes some of its restore locks under TMPDIR. Separate scratch directories
# need an outer lock for both unpacked packages and per-user CLI configuration.
EXCLUSIVE_CACHES = frozenset({"NUGET_PACKAGES", "DOTNET_CLI_HOME"})
