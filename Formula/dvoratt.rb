class Dvoratt < Formula
  desc "Dvorak Typing Practice Terminal App"
  homepage "https://github.com/graelo/dvoratt"
  url "https://github.com/graelo/dvoratt/archive/refs/tags/v0.1.9.tar.gz"
  sha256 "d67da78d7f3a7094501a1f09bf20e6f27cc77d5e9a6c8986f0bf6ac8842f8719"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/dvoratt-0.1.9"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "ab04ca74b0ec065be6f6e29b895c92cb28e6aebf5828c942120c8d8400885140"
    sha256 cellar: :any,                 arm64_linux:  "d7fd6c20fcb0622b8e22b3a98403dda9e5d18f89d885c7b656088ab917528ff3"
    sha256 cellar: :any,                 x86_64_linux: "0f98f439f8b27660941e71fdd67a81a329573a52e36d62e851170bb5cb33e046"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/dvoratt.1"
  end

  test do
    system "true"
  end
end
