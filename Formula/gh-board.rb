class GhBoard < Formula
  desc "Fast terminal dashboard for GitHub PRs, issues, and notifications"
  homepage "https://github.com/graelo/gh-board"
  url "https://github.com/graelo/gh-board/archive/refs/tags/v0.18.5.tar.gz"
  sha256 "26a3cbf8c02d6fc9f86a50c53cf1ea19818834668823016637d8b98d80ee37ba"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/gh-board-0.18.5"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "9b0ca51eb0b0e1e389144aa5183ab32d5f64ebab3112113a74682b49ad8ba8e4"
    sha256 cellar: :any,                 arm64_linux:  "b90fd97c092010752d7e3f8bef8f29c2e2fe8a229a24070ce025a4fed298b505"
    sha256 cellar: :any,                 x86_64_linux: "666fa0eebc3b3a98c007c1ce3e4b56c666fa3d37ae4cb03b1a271732621d81fb"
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
