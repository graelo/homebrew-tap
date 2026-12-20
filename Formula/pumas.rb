class Pumas < Formula
  desc "Power Usage Monitor for Apple Silicon"
  homepage "https://github.com/graelo/pumas"
  url "https://github.com/graelo/pumas/archive/refs/tags/v0.8.0.tar.gz"
  sha256 "5ea126ac5a466e4bad6036f857c6269444996b0fc7763c8f56af08bb38fbf9fa"
  license "MIT"

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/pumas-0.7.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe: "bc21b371852c5716fb14063e1ea3e03680e710115d54cbf16df19426ccb88a86"
  end

  depends_on "rust" => [:build, :test]
  depends_on :macos

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/pumas.1"
    generate_completions_from_executable(bin/"pumas", "generate-completion")
  end

  test do
    assert_match "#compdef pumas", shell_output("#{bin}/pumas generate-completion zsh")
  end
end
