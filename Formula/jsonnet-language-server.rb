class JsonnetLanguageServer < Formula
  desc "Language Server Protocol (LSP) server for Jsonnet (https://jsonnet.org)"
  homepage "https://github.com/grafana/jsonnet-language-server"
  url "https://github.com/grafana/jsonnet-language-server/archive/refs/tags/v0.18.0.tar.gz"
  sha256 "dbb9a00abd004653f83b3ddf29d162e438ab6883bc4b2d0c04d17827f41309b9"
  license "AGPL-3.0-only"

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/jsonnet-language-server-0.18.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "a023e88522965da26a7a4b60b753c1caa2d1552571775c9b75f3a3f2f7da6813"
    sha256 cellar: :any_skip_relocation, arm64_linux:  "68262c2f7548978ec75b57cf19da8d6fecbebbb7c477d0d3778e48287bad8eb7"
    sha256 cellar: :any,                 x86_64_linux: "bda50a99d5996c9048a7094770853f309fb0754cf51940b0b1a40ca6368817a4"
  end

  depends_on "go" => [:build, :test]

  def install
    system "go", "build", *std_go_args(ldflags: "-s -w")
  end

  test do
    assert_match "jsonnet-language-server", shell_output("#{bin}/jsonnet-language-server --version")
  end
end
