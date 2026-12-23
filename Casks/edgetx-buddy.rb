cask "edgetx-buddy" do
  version "0.3.0"
  sha256 arm:   "bd9cba0d5cee612eeac69310a58a890c567de34fae2db5326955291ec8a1600e",
         intel: "a24583c61c77e8da97ec674fe93f62156653112114ca4bd3f16328c8ba44577c"

  on_arm do
    url "https://github.com/EdgeTX/buddy/releases/download/latest/edgetx-buddy-#{version}-arm64.dmg"
  end
  on_intel do
    url "https://github.com/EdgeTX/buddy/releases/download/latest/edgetx-buddy-#{version}-x64.dmg"
  end

  name "EdgeTX Buddy"
  desc "Flash firmware and manage SD card content for EdgeTX radios"
  homepage "https://github.com/EdgeTX/buddy"

  # Upstream publishes a single rolling "latest" pre-release (no version tags),
  # so the version is extracted from the DMG asset names.
  livecheck do
    url :url
    regex(/^edgetx-buddy[._-]v?(\d+(?:\.\d+)*)-arm64\.dmg$/i)
    strategy :github_releases do |items, regex|
      items.flat_map { |item| item["assets"]&.map { |asset| asset["name"][regex, 1] } }
    end
  end

  depends_on macos: :ventura

  app "EdgeTX Buddy.app"

  zap trash: [
    "~/Library/Application Support/EdgeTX Buddy",
    "~/Library/Caches/EdgeTX Buddy",
    "~/Library/Caches/edgetx-buddy",
    "~/Library/Logs/EdgeTX Buddy",
    "~/Library/Preferences/org.edgetx.buddy.plist",
    "~/Library/Saved Application State/org.edgetx.buddy.savedState",
    "~/Library/WebKit/org.edgetx.buddy",
  ]
end
