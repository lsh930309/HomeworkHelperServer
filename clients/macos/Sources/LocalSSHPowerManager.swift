import Foundation

enum LocalSSHPowerManager {
    private static let connectionClosingActions: Set<String> = ["sleep", "restart", "shutdown"]
    private static let healthConnectTimeoutSeconds = 3
    static let healthTimeoutSeconds = healthConnectTimeoutSeconds + 5

    struct ServiceResponse: Decodable, Equatable {
        let accepted: Bool
        let status: String?
        let action: String?
        let capabilities: [String]?
        let message: String?
        let user_session_ready: Bool?

        var readyForPower: Bool {
            accepted && status == "ready" && capabilities?.contains("power") == true && user_session_ready == true
        }

        func acceptsPower(action requestedAction: String) -> Bool {
            accepted && status == "accepted" && action == requestedAction
        }
    }

    private struct ProcessResult {
        let status: Int32
        let stdout: String
        let stderr: String
    }

    struct HealthResult: Equatable {
        enum Outcome: Equatable {
            case reachable
            case unreachable
            case unavailable
        }

        let host: String
        let outcome: Outcome
        let message: String
        let executablePath: String
        let exitStatus: Int32?
        let authenticated: Bool
        let stdout: String
        let stderr: String

        var powerObservation: RemoteSSHPowerObservation {
            if authenticated { return .ready }
            if let response = LocalSSHPowerManager.serviceResponse(from: stdout),
               response.user_session_ready == false || response.status == "denied" ||
               (response.status == "ready" && response.capabilities?.contains("power") == false) {
                return .blocked
            }
            return LocalSSHPowerManager.authenticationRejected(stderr) ? .blocked : .uncertain
        }
    }

    struct PublicIPResult: Equatable {
        let host: String
        let ip: String?
        let message: String
        let executablePath: String
        let exitStatus: Int32?
        let stdout: String
        let stderr: String

        var succeeded: Bool { ip != nil }
    }

    static func command(for action: String) throws -> String {
        switch action {
        case "shutdown", "restart", "sleep":
            return serviceCommand(arguments: ["power", action])
        default:
            throw NSError(domain: "LocalSSHPowerManager", code: 1, userInfo: [NSLocalizedDescriptionKey: "지원하지 않는 SSH 전원 명령입니다: \(action)"])
        }
    }

    static func statusCommand() -> String {
        serviceCommand(arguments: ["status"])
    }

    private static func serviceCommand(arguments: [String]) -> String {
        let executable = #"C:\Program Files\HomeworkHelper\homework_helper_service.exe"#
        return "powershell -NoProfile -NonInteractive -Command \"& '\(executable)' --control \(arguments.joined(separator: " "))\""
    }

    static func serviceResponse(from output: String) -> ServiceResponse? {
        guard let data = output.trimmingCharacters(in: .whitespacesAndNewlines).data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(ServiceResponse.self, from: data)
    }

    private static func authenticationRejected(_ output: String) -> Bool {
        let text = output.lowercased()
        return text.contains("permission denied") || text.contains("host key verification failed")
    }

    static func run(action: String, config: RemotePowerConfigPayload) async throws -> RemoteSSHPowerCommandOutcome {
        let command = try command(for: action)
        var extraArgs: [String] = []
        if connectionClosingActions.contains(action) {
            extraArgs = ["-o", "ServerAliveInterval=2", "-o", "ServerAliveCountMax=2"]
        }

        let host = config.sshHost.trimmingCharacters(in: .whitespacesAndNewlines)
        let user = config.sshUser.trimmingCharacters(in: .whitespacesAndNewlines)
        let keyPath = NSString(string: config.normalizedLocalSSHKeyPath()).expandingTildeInPath
        guard !host.isEmpty, !user.isEmpty, !keyPath.isEmpty, config.sshPort > 0 else {
            throw NSError(domain: "LocalSSHPowerManager", code: 2, userInfo: [NSLocalizedDescriptionKey: "Mac에 저장된 SSH host/user/key path가 없어 SSH 전원 명령을 보낼 수 없습니다."])
        }

        var args = [
            "-i", keyPath,
            "-p", String(config.sshPort),
            "-o", "ConnectTimeout=5",
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes",
        ]
        args.append(contentsOf: extraArgs)
        args.append("\(user)@\(host)")
        args.append(command)

        let result = try await runForResult(executable: "/usr/bin/ssh", arguments: args, timeoutSeconds: 20)
        if let response = serviceResponse(from: result.stdout) {
            if response.acceptsPower(action: action) { return .accepted }
            if !response.accepted, ["denied", "unsupported", "error"].contains(response.status ?? "") {
                let detail = response.message ?? "호스트가 전원 명령을 거절했습니다."
                return .rejected(detail, blocksPower: response.status == "denied")
            }
        }
        if authenticationRejected(result.stderr) {
            return .rejected("SSH 인증 또는 호스트 키 확인에 실패했습니다.", blocksPower: true)
        }
        return .unconfirmed
    }

    static func health(config: RemotePowerConfigPayload) async -> HealthResult {
        let host = config.sshHost.trimmingCharacters(in: .whitespacesAndNewlines)
        let user = config.sshUser.trimmingCharacters(in: .whitespacesAndNewlines)
        let keyPath = NSString(string: config.normalizedLocalSSHKeyPath()).expandingTildeInPath
        guard !host.isEmpty, !user.isEmpty, !keyPath.isEmpty, config.sshPort > 0 else {
            return HealthResult(host: host, outcome: .unavailable, message: "SSH health를 확인할 host/user/key path가 비어 있습니다.", executablePath: "/usr/bin/ssh", exitStatus: nil, authenticated: false, stdout: "", stderr: "")
        }

        let args = [
            "-i", keyPath,
            "-p", String(config.sshPort),
            "-o", "ConnectTimeout=\(healthConnectTimeoutSeconds)",
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes",
            "\(user)@\(host)",
            statusCommand(),
        ]

        do {
            let result = try await runForResult(executable: "/usr/bin/ssh", arguments: args, timeoutSeconds: healthTimeoutSeconds)
            let combined = [result.stdout, result.stderr].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            let lowered = combined.lowercased()
            let response = serviceResponse(from: result.stdout)
            if result.status == 0 && response?.readyForPower == true {
                return HealthResult(host: host, outcome: .reachable, message: "SSH 인증과 권한 서비스의 전원 제어 준비를 확인했습니다.", executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: true, stdout: result.stdout, stderr: result.stderr)
            }
            if result.status == 0 && response?.user_session_ready == false {
                return HealthResult(host: host, outcome: .reachable, message: "로그온 후 사용", executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: false, stdout: result.stdout, stderr: result.stderr)
            }
            if result.status == 0 || response != nil {
                return HealthResult(host: host, outcome: .reachable, message: combined.isEmpty ? "SSH host는 응답했지만 권한 서비스의 전원 제어 준비를 확인하지 못했습니다." : combined, executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: false, stdout: result.stdout, stderr: result.stderr)
            }
            if lowered.contains("connection refused") || authenticationRejected(result.stderr) {
                return HealthResult(host: host, outcome: .reachable, message: combined.isEmpty ? "SSH host는 응답했지만 인증/서비스가 거부되었습니다." : combined, executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: false, stdout: result.stdout, stderr: result.stderr)
            }
            if lowered.contains("timed out")
                || lowered.contains("operation timed out")
                || lowered.contains("no route to host")
                || lowered.contains("host is down")
                || lowered.contains("network is unreachable")
                || lowered.contains("could not resolve hostname") {
                return HealthResult(host: host, outcome: .unreachable, message: combined.isEmpty ? "SSH health 응답이 없습니다." : combined, executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: false, stdout: result.stdout, stderr: result.stderr)
            }
            return HealthResult(host: host, outcome: .unavailable, message: combined.isEmpty ? "SSH health를 판독할 수 없습니다." : combined, executablePath: "/usr/bin/ssh", exitStatus: result.status, authenticated: false, stdout: result.stdout, stderr: result.stderr)
        } catch {
            return HealthResult(host: host, outcome: .unavailable, message: error.localizedDescription, executablePath: "/usr/bin/ssh", exitStatus: nil, authenticated: false, stdout: "", stderr: "")
        }
    }

    static func publicIP(config: RemotePowerConfigPayload, timeoutSeconds: Int = 8) async -> PublicIPResult {
        let host = config.sshHost.trimmingCharacters(in: .whitespacesAndNewlines)
        let user = config.sshUser.trimmingCharacters(in: .whitespacesAndNewlines)
        let keyPath = NSString(string: config.normalizedLocalSSHKeyPath()).expandingTildeInPath
        guard !host.isEmpty, !user.isEmpty, !keyPath.isEmpty, config.sshPort > 0 else {
            return PublicIPResult(host: host, ip: nil, message: "SSH 공인 IP를 확인할 host/user/key path가 비어 있습니다.", executablePath: "/usr/bin/ssh", exitStatus: nil, stdout: "", stderr: "")
        }

        let remoteCommand = """
        powershell -NoProfile -NonInteractive -Command "& { try { (Invoke-RestMethod -UseBasicParsing -Uri 'https://api.ipify.org?format=text' -TimeoutSec \(max(1, timeoutSeconds))).Trim() } catch { 'PUBLIC_IP_ERROR:' + $_.Exception.Message } }"
        """
        let args = [
            "-i", keyPath,
            "-p", String(config.sshPort),
            "-o", "ConnectTimeout=\(max(1, timeoutSeconds))",
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes",
            "\(user)@\(host)",
            remoteCommand
        ]

        do {
            let result = try await runForResult(executable: "/usr/bin/ssh", arguments: args, timeoutSeconds: max(10, timeoutSeconds + 5))
            let combined = [result.stdout, result.stderr].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if let ip = firstIPv4(in: combined), isLikelyPublicIPv4(ip), result.status == 0 {
                return PublicIPResult(host: host, ip: ip, message: "SSH로 호스트 공인 IP를 확인했습니다.", executablePath: "/usr/bin/ssh", exitStatus: result.status, stdout: result.stdout, stderr: result.stderr)
            }
            return PublicIPResult(host: host, ip: nil, message: combined.isEmpty ? "SSH 공인 IP 응답을 판독할 수 없습니다." : combined, executablePath: "/usr/bin/ssh", exitStatus: result.status, stdout: result.stdout, stderr: result.stderr)
        } catch {
            return PublicIPResult(host: host, ip: nil, message: error.localizedDescription, executablePath: "/usr/bin/ssh", exitStatus: nil, stdout: "", stderr: "")
        }
    }

    private static func firstIPv4(in value: String) -> String? {
        let pattern = #"(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let range = NSRange(value.startIndex..<value.endIndex, in: value)
        return regex.matches(in: value, range: range).compactMap { match in
            Range(match.range(at: 1), in: value).map { String(value[$0]) }
        }.first
    }

    private static func isLikelyPublicIPv4(_ value: String) -> Bool {
        let parts = value.split(separator: ".").compactMap { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ (0...255).contains($0) }) else { return false }
        if parts[0] == 10 || parts[0] == 127 || parts[0] == 0 { return false }
        if parts[0] == 172 && (16...31).contains(parts[1]) { return false }
        if parts[0] == 192 && parts[1] == 168 { return false }
        if parts[0] == 169 && parts[1] == 254 { return false }
        if parts[0] == 100 && (64...127).contains(parts[1]) { return false }
        if parts[0] >= 224 { return false }
        return true
    }

    private static func runForResult(executable: String, arguments: [String], timeoutSeconds: Int = 20) async throws -> ProcessResult {
        try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .utility).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: executable)
                process.arguments = arguments
                let output = Pipe()
                let error = Pipe()
                process.standardOutput = output
                process.standardError = error
                var stdoutData = Data()
                var stderrData = Data()
                let outputGroup = DispatchGroup()
                outputGroup.enter()
                DispatchQueue.global(qos: .utility).async {
                    stdoutData = output.fileHandleForReading.readDataToEndOfFile()
                    outputGroup.leave()
                }
                outputGroup.enter()
                DispatchQueue.global(qos: .utility).async {
                    stderrData = error.fileHandleForReading.readDataToEndOfFile()
                    outputGroup.leave()
                }
                do {
                    try process.run()
                    let timeoutLock = NSLock()
                    var didTimeOut = false
                    DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + .seconds(max(1, timeoutSeconds))) {
                        guard process.isRunning else { return }
                        timeoutLock.lock()
                        didTimeOut = true
                        timeoutLock.unlock()
                        process.terminate()
                    }
                    process.waitUntilExit()
                    outputGroup.wait()
                    timeoutLock.lock()
                    let timedOut = didTimeOut
                    timeoutLock.unlock()
                    let stdout = String(data: stdoutData, encoding: .utf8) ?? ""
                    let stderr = String(data: stderrData, encoding: .utf8) ?? ""
                    let timeoutMessage = timedOut ? "\nSSH command timed out after \(max(1, timeoutSeconds))s" : ""
                    continuation.resume(returning: ProcessResult(status: process.terminationStatus, stdout: stdout.trimmingCharacters(in: .whitespacesAndNewlines), stderr: (stderr + timeoutMessage).trimmingCharacters(in: .whitespacesAndNewlines)))
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }
}
