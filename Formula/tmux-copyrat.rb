class TmuxCopyrat < Formula
  desc "Highlight and copy pattern-matched text from tmux panes"
  homepage "https://github.com/graelo/tmux-copyrat"
  url "https://github.com/graelo/tmux-copyrat/archive/refs/tags/v0.9.1.tar.gz"
  sha256 "9283f99bcac5d893bfa3a3eeddc575ffa78d64df978b239ee14055607c6234e8"
  license any_of: ["Apache-2.0", "MIT"]
  revision 1

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/tmux-copyrat-0.9.1_1"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "c85b0e8b1f14545db3c0a8ab71c689db9f710ceb597bbccd0e96aa1e04dfc83f"
    sha256 cellar: :any,                 arm64_linux:  "6cb924b4816a27767bb3d443b1a0826042a52f8f694b82805419269aee559371"
    sha256 cellar: :any,                 x86_64_linux: "f17419c806cb16d43ed81aadf02e4c21c7df50129310a7a82c4b03fd0ad1c44b"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/tmux-copyrat.1", "man/copyrat.1"
  end

  test do
    system "true"
  end
end
