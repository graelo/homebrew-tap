class TmuxCopyrat < Formula
  desc "Highlight and copy pattern-matched text from tmux panes"
  homepage "https://github.com/graelo/tmux-copyrat"
  url "https://github.com/graelo/tmux-copyrat/archive/refs/tags/v0.10.0.tar.gz"
  sha256 "7dac2500da98e39fe2747a6ec6592c19544337dc4971f5b141d8ea2c383b36c3"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/tmux-copyrat-0.9.2"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "e73f305b4c976a1620fce1f23ffdfbf09f53c04174f2c29773d8777003070d76"
    sha256 cellar: :any,                 arm64_linux:  "2a4a0074b5445569e3f38b170309cc49a53fec00c6bac6d07ca888249ebe435d"
    sha256 cellar: :any,                 x86_64_linux: "4c4edd40ffae6218bdf82c8419e25bd08ab43dc62847eee56c4498219ae87152"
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
