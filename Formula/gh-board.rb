class GhBoard < Formula
  desc "Fast terminal dashboard for GitHub PRs, issues, and notifications"
  homepage "https://github.com/graelo/gh-board"
  url "https://github.com/graelo/gh-board/archive/refs/tags/v0.19.0.tar.gz"
  sha256 "73a2eaa980faa99a4a2261afcf381b536bf0f714f6b372eaab7dd74c46361b92"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/gh-board-0.19.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "57c5471b3f6952f8754a3522c7b21979c0c7ac1e40200070a8e670d2b5b85af2"
    sha256 cellar: :any,                 arm64_linux:  "50a4d057ebe6a2637df2646b6a5b28f3bc3ab928637a646ac4c187f80f967ba0"
    sha256 cellar: :any,                 x86_64_linux: "18e4e56a6facafaf82ced4ed6478cfb1e7a56df280002c853b47ead420c18637"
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
