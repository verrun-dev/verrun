# The formula in the tap verrun-dev/homebrew-tap (brew install verrun-dev/tap/verrun), as Formula/verrun.rb there.
# At each release: set url to the sdist of that version and sha256 to its checksum (docs/RELEASING.md).
class Verrun < Formula
  include Language::Python::Virtualenv

  desc "Local-first AI software engineering orchestration with human governance"
  homepage "https://github.com/verrun-dev/verrun"
  url "https://github.com/verrun-dev/verrun/releases/download/v0.1.5/verrun-0.1.5.tar.gz"
  sha256 "e0e3a6c6c380350aaffe49867c5c2b4ffaa22e8f8304a474e8cc6040ebe991be"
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
