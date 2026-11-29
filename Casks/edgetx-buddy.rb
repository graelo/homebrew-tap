cask "edgetx-buddy" do
  version "0.2.0"
  sha256 arm:   "fe940d7672ca3429471f9dd9b2880a292c4200d2404172e09699d4c4161aa714",
         intel: "1926a33b418eacd6467e376f218fc2b4900417aeba00ef1af631893db14222c4f"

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
