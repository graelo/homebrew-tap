class Dvoratt < Formula
  desc "Dvorak Typing Practice Terminal App"
  homepage "https://github.com/graelo/dvoratt"
  url "https://github.com/graelo/dvoratt/archive/refs/tags/v0.1.10.tar.gz"
  sha256 "260183bb64130fa41042f47593f3d9130b7428baf9664c0ae97ae4ab5b8c438e"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/dvoratt-0.1.10"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "ec63f5d55c45e669a47f696fcd6ada9c9783bb1e03c0af278303653751f6be9b"
    sha256 cellar: :any,                 arm64_linux:  "c71c8182516fa66cb29995132bfd920d692c9840590716773284a07b1e1c149e"
    sha256 cellar: :any,                 x86_64_linux: "075ecf0f02c11888e07ec585ca15e0c9b223848fc1b44b754775b5766e9c05e0"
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
