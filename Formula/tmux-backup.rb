class TmuxBackup < Formula
  desc "Backup & restore Tmux sessions"
  homepage "https://github.com/graelo/tmux-backup"
  url "https://github.com/graelo/tmux-backup/archive/refs/tags/v0.9.0.tar.gz"
  sha256 "62297464915af1fae8c84cc22dab0197e8e40a29a2c7608ff815b077ed2431c4"
  license any_of: ["Apache-2.0", "MIT"]

  bottle do
    root_url "https://github.com/graelo/homebrew-tap/releases/download/tmux-backup-0.9.0"
    sha256 cellar: :any_skip_relocation, arm64_tahoe:  "7fc2bafe9612985db3029cc7de0b026030bcdbec146b66aebfcff0b11537a18a"
    sha256 cellar: :any,                 arm64_linux:  "8b6fded46acc4d439e546b9271b1cc675dbece2a3990c30fdbb9113a4448a63d"
    sha256 cellar: :any,                 x86_64_linux: "bf42347e24dd36792dec4d78c257655719900098f7c6fdf84b6dafb5b581df8d"
  end

  depends_on "rust" => [:build, :test]

  def install
    system "cargo", "install", *std_cargo_args
    man1.install "man/tmux-backup.1"
    generate_completions_from_executable(bin/"tmux-backup", "generate-completion")
  end

  test do
    assert_match "#compdef tmux-backup", shell_output("#{bin}/tmux-backup generate-completion zsh")
  end
end
