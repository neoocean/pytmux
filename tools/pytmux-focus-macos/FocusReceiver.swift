import AppKit

private let failed = "pytmux 포커스 수신기를 실행할 수 없습니다. 이슈 상세를 확인하세요."

private func resourcePath(_ name: String) throws -> String {
    guard let url = Bundle.main.url(forResource: name, withExtension: nil) else {
        throw CocoaError(.fileNoSuchFile)
    }
    let path = try String(contentsOf: url, encoding: .utf8)
    guard path.hasPrefix("/") else { throw CocoaError(.fileReadCorruptFile) }
    return path
}

private func deliver(_ url: URL) -> String? {
    do {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: try resourcePath("python"))
        process.arguments = ["-E", "-s", "-X", "utf8", try resourcePath("entry"),
                             "--issue-focus-url", url.absoluteString]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationReason == .exit else { return failed }
        if process.terminationStatus == 0 { return nil }
        if process.terminationStatus == 1,
           let message = String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !message.isEmpty {
            return message
        }
    } catch {
        return failed
    }
    return failed
}

private final class ReceiverDelegate: NSObject, NSApplicationDelegate {
    private let deliveries = DispatchQueue(label: "org.pytmux.issue-focus")

    private var pending = 0

    func application(_ application: NSApplication, open urls: [URL]) {
        pending += 1
        deliveries.async {
            let errors = urls.compactMap(deliver)
            DispatchQueue.main.async { [self] in
                for message in errors {
                    let alert = NSAlert()
                    alert.alertStyle = .warning
                    alert.messageText = "Pytmux Focus"
                    alert.informativeText = message
                    NSApp.activate(ignoringOtherApps: true)
                    alert.runModal()
                }
                pending -= 1
                if pending == 0 { NSApp.terminate(nil) }
            }
        }
    }
}

@main
enum FocusReceiver {
    @MainActor static func main() {
        let app = NSApplication.shared
        let delegate = ReceiverDelegate()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
