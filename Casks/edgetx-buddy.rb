cask "edgetx-buddy" do
  version "0.3.0"
  sha256 arm:   "1b8db49469735b608392adc8da0e4f8f20d940cedc34c384171c4206961b9433",
         intel: "d4ef089f91d51faae51a018a5fe405f65ff739e1f97c6e8727d45c708c61b21d"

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
