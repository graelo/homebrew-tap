class Dvoratt < Formula
  desc "Dvorak Typing Practice Terminal App"
  homepage "https://github.com/graelo/dvoratt"
  url "https://github.com/graelo/dvoratt/archive/refs/tags/v0.1.8.tar.gz"
  sha256 "18cae8bdfec031021dafbbddfb928ae1f55e5fb964149fc985b1cd6e2dd43584"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/dvoratt-0.1.8"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "1448dbd17a708c33da7b90bb0aa40b61515db3a6c4e6c50da7f1309980b470f2"
    sha256 cellar: :any,                 arm64_linux:  "9475edbb0ca9c1bdd6d4b23af6e43ba5c32c17960639f9482217cfb1c5ebba3b"
    sha256 cellar: :any,                 x86_64_linux: "f6ff3b3450a9694ecb08a11ee6c547307273846390e8fcda84d7d9350d25845e"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
  end

  test do
    system "true"
  end
end
