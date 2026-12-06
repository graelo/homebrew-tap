class Pumas < Formula
  desc "Power Usage Monitor for Apple Silicon"
  homepage "https://github.com/graelo/pumas"
  url "https://github.com/graelo/pumas/archive/refs/tags/v0.6.0.tar.gz"
  sha256 "be9f7bf73b63ce7703a0b709da3d3ab970be3e40e34a807094fa07fb22e64d61"
  license "MIT"

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/pumas-0.6.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe: "373abfab83ab0025843af07d6fc7b31b9a801126a0a5ad93271c643c925cca96"
  end

  depends_on "rust" => [:build, :test]
  depends_on :macos

  def install
    system "cargo", "install", *std_cargo_args
    generate_completions_from_executable(bin/"pumas", "generate-completion")
  end

  test do
    assert_match "#compdef pumas", shell_output("#{bin}/pumas generate-completion zsh")
  end
end
