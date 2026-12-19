class Podfeed < Formula
  desc "Podcasts feed generator"
  homepage "https://github.com/graelo/podfeed"
  url "https://github.com/graelo/podfeed/archive/refs/tags/v0.3.8.tar.gz"
  sha256 "52e3c8a45ff802e27c1a6db7f952f63d6b12f8029177f830310a2a9e9d872ca7"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/podfeed-0.3.8"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "059837031437b7d4d3393ddbe9c3e617a6c5d56c023364ebe78ece5b6a94a8ff"
    sha256 cellar: :any,                 arm64_linux:  "668806c97bdf111e8de534efe8093cc55094db0040e9efa9d296396e479c2bd6"
    sha256 cellar: :any,                 x86_64_linux: "02e4092dc6c9ecf781aef90d6a10e711f24dac8d8415f71a37c7df90821d73b8"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/podfeed.1"
    generate_completions_from_executable(bin/"podfeed", "generate-completion")
  end

  test do
    assert_match "#compdef podfeed", shell_output("#{bin}/podfeed generate-completion zsh")
  end
end
