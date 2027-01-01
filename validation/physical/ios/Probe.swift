import Foundation
import Security
import SwiftUI

@main
struct Probe: App {
    init() {
        let args = CommandLine.arguments
        guard args.count >= 3 else { return }
        let resultURL = URL.temporaryDirectory.appending(path: "result-\(args[2]).json")
        guard let root = ProcessInfo.processInfo.environment["PINBALL_PROBE_OUTBOX"] else { return }
        let file = URL(fileURLWithPath: root, isDirectory: true).appending(path: "outbox.json")
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "org.pinball.branch-probe",
            kSecAttrAccount as String: "session"
        ]
        var result: [String: Any] = ["outboxPath": file.path]
        do {
            if args[1] == "write" {
                try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                        withIntermediateDirectories: true)
                try JSONEncoder().encode(args[4]).write(to: file, options: [.atomic, .completeFileProtection])
                let attributes = [kSecValueData as String: Data(args[3].utf8)]
                var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
                if status == errSecItemNotFound {
                    var item = query.merging(attributes) { _, new in new }
                    item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
                    status = SecItemAdd(item as CFDictionary, nil)
                }
                result["writeStatus"] = status
            }
            if FileManager.default.fileExists(atPath: file.path) {
                result["outbox"] = try JSONDecoder().decode(String.self, from: Data(contentsOf: file))
            }
            var request = query
            request[kSecReturnData as String] = true
            var value: CFTypeRef?
            let status = SecItemCopyMatching(request as CFDictionary, &value)
            result["readStatus"] = status
            if let bytes = value as? Data {
                result["session"] = String(decoding: bytes, as: UTF8.self)
            }
        } catch {
            result["error"] = String(describing: error)
        }
        do {
            let data = try JSONSerialization.data(withJSONObject: result)
            try data.write(to: resultURL, options: .atomic)
        } catch {
            print("Could not publish probe result: \(error)")
        }
    }

    var body: some Scene {
        WindowGroup { Text("Pinball branch probe") }
    }
}
