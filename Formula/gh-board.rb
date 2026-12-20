class GhBoard < Formula
  desc "Fast terminal dashboard for GitHub PRs, issues, and notifications"
  homepage "https://github.com/graelo/gh-board"
  url "https://github.com/graelo/gh-board/archive/refs/tags/v0.19.0.tar.gz"
  sha256 "73a2eaa980faa99a4a2261afcf381b536bf0f714f6b372eaab7dd74c46361b92"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/gh-board-0.19.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "54b0a405fa0f4c7c344118e7645456f8f009e3400349c508df5bf031ab5a7ee4"
    sha256 cellar: :any,                 arm64_linux:  "b9fedebdcd76e8fc5eb4620562a38da00dd0410cc5819d88505943ed326dba47"
    sha256 cellar: :any,                 x86_64_linux: "15033ca49610067b26b916e90f0c5f1eadecee87255f231e3150d26f4437ad37"
  end

  depends_on "rust" => :build

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/gh-board.1"
  end

  test do
    system "true"
  end
end
