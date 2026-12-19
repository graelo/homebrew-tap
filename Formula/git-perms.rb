class GitPerms < Formula
  desc "Store and restore Unix file permissions across git operations"
  homepage "https://github.com/graelo/git-perms"
  url "https://github.com/graelo/git-perms/archive/refs/tags/v0.0.3.tar.gz"
  sha256 "0843d97729174c698ad17f32fb0d8ea2b0807c847c2359bfdd1fea8687b7fd34"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/git-perms-0.0.3"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "4451e0f960f1e6f44264acd644c4bcadc252fdaaeca175c3e4ef6b4a8100d313"
    sha256 cellar: :any,                 arm64_linux:  "53ba414f82d8e1b238fe05e86967826b29fc13528348222b24f37294bf0b3dac"
    sha256 cellar: :any,                 x86_64_linux: "d834b51099183cbc5001509ae0190d2312b980df4e7f7185064e0501f4cf4fdf"
  end

  depends_on "rust" => :build

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/git-perms.1"
  end

  test do
    system "true"
  end
end
