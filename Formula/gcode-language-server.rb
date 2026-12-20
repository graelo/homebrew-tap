class GcodeLanguageServer < Formula
  desc "LSP server for GCode"
  homepage "https://github.com/graelo/gcode-language-server"
  url "https://github.com/graelo/gcode-language-server/archive/refs/tags/v0.0.3.tar.gz"
  sha256 "6cd038b93fd0fcf5283daf09840be3521624ed398a21b782f78dbd533d888ddf"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/gcode-language-server-0.0.3"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "ff5dd02b613060c9a06bd029d773505b846d49d8ed8aa600923abe928500c8b9"
    sha256 cellar: :any,                 arm64_linux:  "01a67cd474be2a5921a991f9c6cbd0771d8b9b44fdc9e5ffed6c53d3cf46339f"
    sha256 cellar: :any,                 x86_64_linux: "2d76fd2d131469aa80a37d209a17084e23662d20e22e6c03c71cfd7ed239f8ae"
  end

  depends_on "rust" => :build

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/gcode-ls.1"
  end

  test do
    system "true"
  end
end
