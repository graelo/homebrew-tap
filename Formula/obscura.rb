class Obscura < Formula
  desc "Open-source headless browser engine for AI agents and web scraping"
  homepage "https://github.com/h4ckf0r0day/obscura"
  url "https://github.com/h4ckf0r0day/obscura/archive/refs/tags/v0.2.8.tar.gz"
  sha256 "aa75a0cfd0336fb790faa074b5c971c6975e987a477f3aeb75c2226e6fa9ddca"
  license "Apache-2.0"

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/obscura-0.2.8"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "c59a0d8081b3cb204f85f60761bc0b2a6807cebfad34ff4677aa8c754c5c0d20"
    sha256 cellar: :any,                 arm64_linux:  "3048562f0cb44e73750b40b8ab68e45a28a66525b16751a9c94d91381f001cca"
    sha256 cellar: :any,                 x86_64_linux: "fbb11b2404841cb22290d37fc399f1d7c8354ea09069126bff8eafce6b4f88cb"
  end

  depends_on "rust" => :build

  def install
    system "cargo", "install", *std_cargo_args(path: "crates/obscura-cli")
  end

  test do
    assert_match "fetch", shell_output("#{bin}/obscura --help")
  end
end
