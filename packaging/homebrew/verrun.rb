# The formula in the tap verrun-dev/homebrew-tap (brew install verrun-dev/tap/verrun), as Formula/verrun.rb there.
# At each release: set url to the sdist of that version and sha256 to its checksum (docs/RELEASING.md).
class Verrun < Formula
  include Language::Python::Virtualenv

  desc "Local-first AI software engineering orchestration with human governance"
  homepage "https://github.com/verrun-dev/verrun"
  url "https://github.com/verrun-dev/verrun/releases/download/v0.8.0b3/verrun-0.8.0b3.tar.gz"
  sha256 "275a94921c94b55d50b428be5fd8033641bb40b2c33f1d13cd607dc558e069a2"
  license "Apache-2.0"

  depends_on "python@3.13"

  def install
    virtualenv_install_with_resources # no resources: Verrun uses the standard library only
  end

  test do
    assert_match "verrun #{version}", shell_output("#{bin}/verrun --version")
    assert_match "usage: verrun COMMAND", shell_output("#{bin}/verrun --help")
  end
end
