class Tik < Formula
  desc "Count LLM tokens in text files"
  homepage "https://github.com/graelo/tik"
  url "https://github.com/graelo/tik/archive/refs/tags/v0.2.2.tar.gz"
  sha256 "d5dd374106fdfb1f8f85afc9e4135d216f65067d9448520fedb0107b3c016e59"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/tik-0.2.2"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "e418fbfa5ed18b33e43157e0d34bd76bc1b143c2d803f3cddb430fda0ed54f2f"
    sha256 cellar: :any,                 arm64_linux:  "ecf28c8ec51adbd3e8a14880dbb2aeb20c4c0d5b628ac67f20ebe593e65e6754"
    sha256 cellar: :any,                 x86_64_linux: "9f86ad196cdd48fa48b9bd36dadc3a308cf8c78092d82373266671696a672b96"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/tik.1"
    generate_completions_from_executable(bin/"tik", "generate-completion")
  end

  test do
    assert_match "#compdef tik", shell_output("#{bin}/tik generate-completion zsh")
    assert_equal "2\n", pipe_output("#{bin}/tik", "hello world")
  end
end
