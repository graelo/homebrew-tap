class Podfeed < Formula
  desc "Podcasts feed generator"
  homepage "https://github.com/graelo/podfeed"
  url "https://github.com/graelo/podfeed/archive/refs/tags/v0.3.7.tar.gz"
  sha256 "0edf889feceb752f9cb8fb5fa50b882ebee30be1925973b98424c0e6c41b6fa9"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/podfeed-0.3.7"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "344f58909a7d0dee816742cea15e90ff58ae43b013cba5740399eb28a194ea93"
    sha256 cellar: :any,                 arm64_linux:  "ae75996606e48399fcb09b7af52046577835c2822b4c6775349f3845758dfdd2"
    sha256 cellar: :any,                 x86_64_linux: "0782c475fcd702bebbdd4b9a0591241819d535662eee8d8a5af29f202758e8ca"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    generate_completions_from_executable(bin/"podfeed", "generate-completion")
  end

  test do
    assert_match "#compdef podfeed", shell_output("#{bin}/podfeed generate-completion zsh")
  end
end
