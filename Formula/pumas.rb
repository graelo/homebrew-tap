class Pumas < Formula
  desc "Power Usage Monitor for Apple Silicon"
  homepage "https://github.com/graelo/pumas"
  url "https://github.com/graelo/pumas/archive/refs/tags/v0.7.0.tar.gz"
  sha256 "aaa7512e8909d442610a42ed4bb324c44e4f99e1962dc2ef2ce02e7a53ef5ea2"
  license "MIT"

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/pumas-0.6.1"
    sha256 cellar: :any_skip_relocation, arm64_tahoe: "3e78dea2d4f6a3319c482727054c61fe0f53c7045e5433cb2207d816063c15c7"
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
