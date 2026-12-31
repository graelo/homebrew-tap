class TmuxCopyrat < Formula
  desc "Highlight and copy pattern-matched text from tmux panes"
  homepage "https://github.com/graelo/tmux-copyrat"
  url "https://github.com/graelo/tmux-copyrat/archive/refs/tags/v0.10.0.tar.gz"
  sha256 "7dac2500da98e39fe2747a6ec6592c19544337dc4971f5b141d8ea2c383b36c3"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/tmux-copyrat-0.10.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "e6a02ae437f6c4490efbb3493728f3006787fa54f2a1ed98d40c7b0a18d345e2"
    sha256 cellar: :any,                 arm64_linux:  "3bc4332eccb30ec08148f1b9f85874c7944edcc25aa756117955778f553c482a"
    sha256 cellar: :any,                 x86_64_linux: "c88337b3adf4d7b4fd14f433c65190b2e3dd0e5ee18959329fea1cc4be8005a9"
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
