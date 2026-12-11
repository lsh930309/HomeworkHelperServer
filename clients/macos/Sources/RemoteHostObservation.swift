import Foundation

// Live evidence is owned here. API authentication and app readiness never determine
// whether the PC or its independently running Apollo service is reachable.
struct RemoteHostIdentity: Equatable {
    let baseURL: String
    let moonlightHostUUID: String
    let token: String
    let sshHost: String
    let sshUser: String
    let sshKeyPath: String
    let sshPort: Int

    // Discovering a previously unknown Moonlight registration is not a host change.
    func isSameHost(as current: RemoteHostIdentity) -> Bool {
        self == current || (moonlightHostUUID.isEmpty
            && self == RemoteHostIdentity(baseURL: current.baseURL, moonlightHostUUID: "", token: current.token,
                sshHost: current.sshHost, sshUser: current.sshUser, sshKeyPath: current.sshKeyPath, sshPort: current.sshPort))
    }

    func isSamePowerTarget(as current: RemoteHostIdentity) -> Bool {
        guard let host = URL(string: baseURL)?.host, let currentHost = URL(string: current.baseURL)?.host else { return false }
        return host.caseInsensitiveCompare(currentHost) == .orderedSame &&
            sshHost == current.sshHost && sshUser == current.sshUser && sshKeyPath == current.sshKeyPath && sshPort == current.sshPort
    }
}

enum RemotePCObservation: Equatable { case unknown, reachable, unreachable, unavailable }
enum RemoteApolloObservation: Equatable { case unknown, ready, unavailable, identityMismatch, notConfigured }
enum RemoteAppObservation: Equatable { case unknown, ready, waiting, authRejected, notPaired }
enum RemoteSSHPowerObservation { case ready, blocked, uncertain }
enum RemoteSSHPowerCommandOutcome {
    case accepted
    case rejected(String, blocksPower: Bool = false)
    case unconfirmed
}

struct RemoteHostObservationSnapshot: Equatable {
    var pc: RemotePCObservation = .unknown
    var apollo: RemoteApolloObservation = .unknown
    var app: RemoteAppObservation = .unknown

    var canStream: Bool { apollo == .ready }
    var shouldWake: Bool { pc == .unreachable && apollo != .ready && app != .ready }
    var appReady: Bool { app == .ready }

    func label(availability: RemoteHostAvailabilityState = .unknown, isPaired: Bool = true, isSyncing: Bool = false) -> String {
        if !isPaired { return "페어링 해제됨" }
        if isSyncing && app == .ready { return "동기화 중" }
        switch availability {
        case .goingOffline, .waking, .restarting, .reconnecting, .authRejected:
            return availability.label
        default:
            break
        }
        if pc == .unreachable && apollo != .ready && app != .ready {
            return "호스트 응답 없음"
        }
        if pc == .reachable || apollo == .ready || app == .ready {
            if app == .ready { return "페어링됨" }
            if app == .authRejected { return "인증 확인 필요" }
            if apollo != .ready { return "스트리밍 대기" }
            return "호스트 대기"
        }
        if pc == .unavailable { return "Tailscale 오류" }
        return availability == .agentUnavailable ? availability.label : "상태 확인 중"
    }
}

struct RemoteHostObservationRequest: Equatable {
    let identity: RemoteHostIdentity
    let sequence: UInt64
}

struct RemoteHostObservationStore {
    private enum PowerCommand {
        case idle
        case sending(action: String, request: RemoteHostObservationRequest)
        case observing(action: String, accepted: Bool, until: Date, sawDisconnect: Bool)
        case finished(String)

        var feedback: String? {
            switch self {
            case .idle: return nil
            case .sending: return "전원 명령 전송 중"
            case .observing(_, let accepted, _, _):
                return accepted ? "호스트가 수락했습니다. 전원 전환을 확인하는 중입니다." : "수락 미확인 · 호스트 상태를 확인하는 중입니다."
            case .finished(let message): return message
            }
        }
    }

    private(set) var identity: RemoteHostIdentity?
    private(set) var snapshot = RemoteHostObservationSnapshot()
    private var sequence: UInt64 = 0
    private var acceptedSequence: UInt64 = 0
    private var acceptedSSHSequence: UInt64 = 0
    private var sshReadyUntil: Date?
    private var powerCommand = PowerCommand.idle

    var powerActionFeedback: String? { powerCommand.feedback }

    mutating func reset(to identity: RemoteHostIdentity) {
        guard self.identity != identity else { return }
        let samePowerTarget = self.identity?.isSamePowerTarget(as: identity) == true
        self.identity = identity
        sequence &+= 1
        acceptedSequence = sequence
        acceptedSSHSequence = sequence
        snapshot = RemoteHostObservationSnapshot()
        if !samePowerTarget {
            sshReadyUntil = nil
            powerCommand = .idle
        }
    }

    mutating func begin(for identity: RemoteHostIdentity) -> RemoteHostObservationRequest {
        reset(to: identity)
        sequence &+= 1
        return RemoteHostObservationRequest(identity: identity, sequence: sequence)
    }

    mutating func accept(_ snapshot: RemoteHostObservationSnapshot, for request: RemoteHostObservationRequest) -> Bool {
        guard isNewer(request) else { return false }
        acceptedSequence = request.sequence
        self.snapshot = snapshot
        return true
    }

    // SSH and the full snapshot can finish independently. Neither replaces the other's evidence.
    mutating func acceptSSHPower(
        _ observation: RemoteSSHPowerObservation, for request: RemoteHostObservationRequest,
        connectionLost: Bool = false, now: Date, validFor: TimeInterval
    ) -> Bool {
        guard request.identity == identity, request.sequence > acceptedSSHSequence else { return false }
        acceptedSSHSequence = request.sequence
        expirePowerCommand(at: now)
        switch observation {
        case .ready: sshReadyUntil = now.addingTimeInterval(validFor)
        case .blocked: sshReadyUntil = nil
        case .uncertain: break
        }

        if case .observing(let action, let accepted, let until, let sawDisconnect) = powerCommand {
            if connectionLost && observation == .uncertain {
                sshReadyUntil = nil
                powerCommand = .observing(action: action, accepted: accepted, until: until, sawDisconnect: true)
            } else if sawDisconnect && observation == .ready {
                powerCommand = accepted ? .idle : .finished("명령 수락 미확인 · 호스트의 전원 제어 준비를 다시 확인했습니다.")
            }
        }
        return true
    }

    func canSendPower(at now: Date) -> Bool {
        switch powerCommand {
        case .sending: return false
        case .observing(_, _, let until, _) where now < until: return false
        default: return sshReadyUntil.map { now < $0 } ?? false
        }
    }

    mutating func beginPowerCommand(_ action: String, for identity: RemoteHostIdentity, now: Date) -> RemoteHostObservationRequest? {
        expirePowerCommand(at: now)
        guard identity == self.identity, canSendPower(at: now) else { return nil }
        let request = begin(for: identity)
        powerCommand = .sending(action: action, request: request)
        return request
    }

    @discardableResult
    mutating func finishPowerCommand(
        _ result: RemoteSSHPowerCommandOutcome, for request: RemoteHostObservationRequest,
        now: Date, observeFor: TimeInterval
    ) -> Bool {
        guard case .sending(let action, let pending) = powerCommand, pending == request else { return false }
        switch result {
        case .rejected(let detail, let blocksPower):
            if blocksPower {
                sshReadyUntil = nil
                acceptedSSHSequence = sequence
            }
            powerCommand = .finished(detail)
        case .accepted, .unconfirmed:
            let accepted: Bool
            if case .accepted = result { accepted = true } else { accepted = false }
            sshReadyUntil = nil
            acceptedSSHSequence = sequence
            powerCommand = .observing(action: action, accepted: accepted, until: now.addingTimeInterval(observeFor), sawDisconnect: false)
        }
        return true
    }

    func powerStateNeedsRefresh(at now: Date) -> Bool {
        if let sshReadyUntil, now >= sshReadyUntil { return true }
        if case .observing(_, _, let until, _) = powerCommand { return now >= until }
        return false
    }

    mutating func expirePowerCommand(at now: Date) {
        if let sshReadyUntil, now >= sshReadyUntil { self.sshReadyUntil = nil }
        guard case .observing(let action, let accepted, let until, let sawDisconnect) = powerCommand, now >= until else { return }
        if action != "restart" && accepted && sawDisconnect {
            powerCommand = .idle
        } else {
            powerCommand = .finished(accepted ? "전원 전환을 확인하지 못했습니다." : "전원 명령 수락을 확인하지 못했습니다.")
        }
    }

    func isLatest(_ request: RemoteHostObservationRequest) -> Bool {
        request.identity == identity && request.sequence == sequence
    }

    private func isNewer(_ request: RemoteHostObservationRequest) -> Bool {
        request.identity == identity && request.sequence > acceptedSequence
    }

    static func pollDelaySeconds(screenVisible: Bool, userBaseIntervalSeconds: Int = 5) -> UInt64 {
        screenVisible ? UInt64(min(60, max(1, userBaseIntervalSeconds))) : 15
    }
}

enum RemoteApolloProbe {
    static func endpoint(host: String, target: LocalMoonlightHostCandidate) -> URL? {
        let configuredPort: Int
        if target.manualAddress.caseInsensitiveCompare(host) == .orderedSame { configuredPort = target.manualPort }
        else if target.localAddress.caseInsensitiveCompare(host) == .orderedSame { configuredPort = target.localPort }
        else if target.remoteAddress.caseInsensitiveCompare(host) == .orderedSame { configuredPort = target.remotePort }
        else if target.ipv6Address.caseInsensitiveCompare(host) == .orderedSame { configuredPort = target.ipv6Port }
        else { configuredPort = 0 }
        var components = URLComponents()
        components.scheme = "http"
        components.host = host
        components.port = configuredPort > 0 ? configuredPort : 47989
        components.path = "/serverinfo"
        return components.url
    }

    static func observe(host: String, target: LocalMoonlightHostCandidate?) async -> RemoteApolloObservation {
        guard let target, !target.uuid.isEmpty, let url = endpoint(host: host, target: target) else { return .notConfigured }
        var request = URLRequest(url: url)
        request.timeoutInterval = 3
        request.cachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let response = response as? HTTPURLResponse, response.statusCode == 200 else { return .unavailable }
            return decodeServerInfo(data, expectedUUID: target.uuid)
        } catch { return .unavailable }
    }

    static func decodeServerInfo(_ data: Data, expectedUUID: String) -> RemoteApolloObservation {
        let reader = ServerInfoReader()
        let parser = XMLParser(data: data)
        parser.delegate = reader
        guard parser.parse(), reader.statusCode == "200", !reader.uniqueID.isEmpty else { return .unavailable }
        return reader.uniqueID.caseInsensitiveCompare(expectedUUID) == .orderedSame ? .ready : .identityMismatch
    }

    private final class ServerInfoReader: NSObject, XMLParserDelegate {
        var statusCode = ""
        var uniqueID = ""
        private var element = ""
        func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName: String?, attributes attributeDict: [String: String] = [:]) {
            element = elementName.lowercased()
            if element == "root" { statusCode = attributeDict["status_code"] ?? "" }
        }
        func parser(_ parser: XMLParser, foundCharacters string: String) {
            if element == "uniqueid" { uniqueID += string }
        }
        func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName: String?) {
            if elementName.lowercased() == "uniqueid" { uniqueID = uniqueID.trimmingCharacters(in: .whitespacesAndNewlines) }
            element = ""
        }
    }
}
