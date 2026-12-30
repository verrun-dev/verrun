# The formula in the tap verrun-dev/homebrew-tap (brew install verrun-dev/tap/verrun), as Formula/verrun.rb there.
# At each release: set url to the sdist of that version and sha256 to its checksum (docs/RELEASING.md).
class Verrun < Formula
  include Language::Python::Virtualenv

  desc "Local-first AI software engineering orchestration with human governance"
  homepage "https://github.com/verrun-dev/verrun"
  url "https://github.com/verrun-dev/verrun/releases/download/v0.8.0b2/verrun-0.8.0b2.tar.gz"
  sha256 "93ba91fd3cac2ecfa4932833fb03c3b9a0995c58b6c342d26438749678d96dad"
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
