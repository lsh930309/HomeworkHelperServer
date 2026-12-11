import XCTest
@testable import HomeworkHelperRemote

final class RemoteHostObservationTests: XCTestCase {
    private func identity(host: String = "desktop", token: String = "stored-token", uuid: String = "host-id", sshHost: String? = nil) -> RemoteHostIdentity {
        RemoteHostIdentity(baseURL: "http://\(host):8000", moonlightHostUUID: uuid, token: token,
            sshHost: sshHost ?? host, sshUser: "owner", sshKeyPath: "/fixture/key", sshPort: 22)
    }

    func testLoginScreenStreamingDoesNotRequireAppOrAppAuthentication() {
        for app in [RemoteAppObservation.waiting, .authRejected, .notPaired] {
            let observed = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: app)
            XCTAssertTrue(observed.canStream)
            XCTAssertFalse(observed.appReady)
            XCTAssertFalse(observed.shouldWake)
            XCTAssertEqual(observed.label(), app == .authRejected ? "인증 확인 필요" : "호스트 대기")
        }
    }

    func testPCReachabilityPreventsWakeEvenWhenApolloAndAppAreUnavailable() {
        let observed = RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable, app: .waiting)
        XCTAssertFalse(observed.shouldWake)
        XCTAssertFalse(observed.canStream)
        XCTAssertEqual(observed.label(), "스트리밍 대기")
    }

    func testUnavailablePingCannotDeclareThePCOffOrTriggerWake() {
        let observed = RemoteHostObservationSnapshot(pc: .unavailable, apollo: .unavailable, app: .waiting)
        XCTAssertFalse(observed.shouldWake)
        XCTAssertEqual(observed.label(), "Tailscale 오류")
    }

    func testAcceptedPowerIntentIsAnExpectationNotPhysicalOffProof() {
        let observed = RemoteHostObservationSnapshot(pc: .unreachable, apollo: .unavailable, app: .waiting)
        XCTAssertTrue(observed.shouldWake)
        XCTAssertEqual(observed.label(), "호스트 응답 없음")
        XCTAssertEqual(observed.label(availability: .goingOffline), "종료 대기 중")
    }

    func testExistingStatusLabelsAndAdditionalPreloginStates() {
        let ready = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready)
        XCTAssertEqual(ready.label(), "페어링됨")
        XCTAssertEqual(ready.label(isSyncing: true), "동기화 중")
        XCTAssertEqual(ready.label(isPaired: false), "페어링 해제됨")
        let waiting = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .waiting)
        XCTAssertEqual(waiting.label(), "호스트 대기")
        for state in [RemoteHostAvailabilityState.goingOffline, .waking, .restarting, .reconnecting, .authRejected] {
            XCTAssertEqual(waiting.label(availability: state), state.label)
        }
        XCTAssertEqual(RemoteHostObservationSnapshot().label(), "상태 확인 중")
        XCTAssertEqual(RemoteHostObservationSnapshot().label(availability: .agentUnavailable), "서버 응답 없음")
        XCTAssertEqual(RemoteHostObservationSnapshot(pc: .unreachable).label(availability: .offlineExpected), "호스트 응답 없음")
        XCTAssertEqual(RemoteHostObservationSnapshot(pc: .reachable, apollo: .identityMismatch).label(), "스트리밍 대기")
    }

    func testChangingHostRejectsItsLateResponsesAndClearsPowerCapability() {
        var store = RemoteHostObservationStore()
        let request = store.begin(for: identity())
        let now = Date(timeIntervalSince1970: 100)
        let ready = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: request, now: now, validFor: 10))
        store.reset(to: identity(host: "another"))
        XCTAssertFalse(store.accept(ready, for: request))
        XCTAssertFalse(store.snapshot.canStream)
        XCTAssertFalse(store.canSendPower(at: now))
        XCTAssertFalse(store.acceptSSHPower(.ready, for: request, now: now, validFor: 10))
    }

    func testNewestRequestWinsWhenReceiptsArriveInReverseOrder() {
        var store = RemoteHostObservationStore()
        let old = store.begin(for: identity())
        let fresh = store.begin(for: identity())
        let freshSnapshot = RemoteHostObservationSnapshot(pc: .unreachable, apollo: .unavailable, app: .waiting)
        XCTAssertTrue(store.accept(freshSnapshot, for: fresh))
        XCTAssertFalse(store.accept(RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready), for: old))
        XCTAssertEqual(store.snapshot, freshSnapshot)
    }

    func testOverlappingChecksFinishingInOrderAreBothAccepted() {
        var store = RemoteHostObservationStore()
        let first = store.begin(for: identity())
        let second = store.begin(for: identity())
        let ready = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready)
        let unavailable = RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable, app: .ready)
        XCTAssertTrue(store.accept(ready, for: first))
        XCTAssertEqual(store.snapshot, ready)
        XCTAssertTrue(store.accept(unavailable, for: second))
        XCTAssertEqual(store.snapshot, unavailable)
    }

    func testEarlierCheckIsAcceptedButIsNotTheLatest() {
        var store = RemoteHostObservationStore()
        let first = store.begin(for: identity())
        XCTAssertTrue(store.isLatest(first))
        let second = store.begin(for: identity())
        XCTAssertTrue(store.accept(RemoteHostObservationSnapshot(apollo: .ready), for: first))
        XCTAssertFalse(store.isLatest(first))
        XCTAssertTrue(store.isLatest(second))
        store.reset(to: identity(host: "another"))
        XCTAssertFalse(store.isLatest(second))
    }

    func testAcceptedNegativeResultRejectsAnEarlierLateReadyWhileAThirdCheckRuns() {
        var store = RemoteHostObservationStore()
        let first = store.begin(for: identity())
        let second = store.begin(for: identity())
        let third = store.begin(for: identity())
        let ready = RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready)
        XCTAssertTrue(store.accept(RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable), for: second))
        XCTAssertFalse(store.accept(ready, for: first))
        XCTAssertFalse(store.snapshot.canStream)
        XCTAssertTrue(store.accept(ready, for: third))
        XCTAssertTrue(store.snapshot.canStream)
    }

    func testSSHUpdateKeepsApolloAndDoesNotBlockAnEarlierFullCheck() {
        var store = RemoteHostObservationStore()
        let now = Date(timeIntervalSince1970: 100)
        let initial = store.begin(for: identity())
        XCTAssertTrue(store.accept(RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable, app: .ready), for: initial))
        let full = store.begin(for: identity())
        let ssh = store.begin(for: identity())
        XCTAssertTrue(store.acceptSSHPower(.ready, for: ssh, now: now, validFor: 10))
        XCTAssertEqual(store.snapshot, RemoteHostObservationSnapshot(pc: .reachable, apollo: .unavailable, app: .ready))
        XCTAssertTrue(store.canSendPower(at: now))
        XCTAssertTrue(store.accept(RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready), for: full))
        XCTAssertTrue(store.snapshot.canStream)
        XCTAssertFalse(store.acceptSSHPower(.blocked, for: full, now: now, validFor: 10))
        XCTAssertTrue(store.canSendPower(at: now))
        store.reset(to: identity(host: "another"))
        XCTAssertFalse(store.acceptSSHPower(.ready, for: ssh, now: now, validFor: 10))
        XCTAssertFalse(store.canSendPower(at: now))
    }

    func testReturningToAHostRejectsResultsFromBeforeTheSwitch() {
        var store = RemoteHostObservationStore()
        let old = store.begin(for: identity())
        store.reset(to: identity(host: "another"))
        store.reset(to: identity())
        XCTAssertFalse(store.accept(RemoteHostObservationSnapshot(pc: .reachable, apollo: .ready, app: .ready), for: old))
        XCTAssertFalse(store.acceptSSHPower(.ready, for: old, now: Date(timeIntervalSince1970: 100), validFor: 10))
        XCTAssertEqual(store.snapshot, RemoteHostObservationSnapshot())
        let fresh = store.begin(for: identity())
        XCTAssertTrue(store.accept(RemoteHostObservationSnapshot(apollo: .ready), for: fresh))
    }

    func testOnlyDiscoveringAnUnknownRegistrationKeepsTheSameHost() {
        XCTAssertTrue(identity().isSameHost(as: identity()))
        XCTAssertTrue(identity(uuid: "").isSameHost(as: identity()))
        XCTAssertFalse(identity().isSameHost(as: identity(uuid: "")))
        XCTAssertFalse(identity().isSameHost(as: identity(uuid: "other-id")))
        for changed in [identity(host: "another"), identity(token: "replacement"), identity(sshHost: "another")] {
            XCTAssertFalse(identity(uuid: "").isSameHost(as: changed))
        }
    }

    func testCredentialChangesInvalidatePendingAuthenticatedResponse() {
        var store = RemoteHostObservationStore()
        let request = store.begin(for: identity())
        store.reset(to: identity(token: "replacement"))
        XCTAssertFalse(store.accept(RemoteHostObservationSnapshot(app: .ready), for: request))
    }

    func testObservationCadenceContinuesWhenAppIsAbsent() {
        XCTAssertEqual(RemoteHostObservationStore.pollDelaySeconds(screenVisible: true), 5)
        XCTAssertEqual(RemoteHostObservationStore.pollDelaySeconds(screenVisible: false), 15)
        XCTAssertEqual(RemoteHostObservationStore.pollDelaySeconds(screenVisible: true, userBaseIntervalSeconds: 12), 12)
        XCTAssertEqual(RemoteHostObservationStore.pollDelaySeconds(screenVisible: false, userBaseIntervalSeconds: 60), 15)
    }

    func testTransientSSHFailuresKeepOnlyRecentReadiness() {
        var store = RemoteHostObservationStore()
        let now = Date(timeIntervalSince1970: 100)
        let host = identity()
        let initial = store.begin(for: host)
        XCTAssertFalse(store.canSendPower(at: now))
        XCTAssertTrue(store.acceptSSHPower(.ready, for: initial, now: now, validFor: 10))

        let missed = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.uncertain, for: missed, now: now + 3, validFor: 10))
        let temporaryConnectionLoss = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.uncertain, for: temporaryConnectionLoss, connectionLost: true, now: now + 4, validFor: 10))
        XCTAssertTrue(store.canSendPower(at: now + 9))
        XCTAssertFalse(store.canSendPower(at: now + 11))

        let recovered = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: recovered, now: now + 12, validFor: 10))
        XCTAssertTrue(store.canSendPower(at: now + 12))

        let late = store.begin(for: host)
        let denied = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.blocked, for: denied, now: now + 13, validFor: 10))
        XCTAssertFalse(store.acceptSSHPower(.ready, for: late, now: now + 14, validFor: 10))
        XCTAssertFalse(store.canSendPower(at: now + 14))
    }

    func testAcceptedRestartRequiresNewLossAndReadinessBeforeUnlocking() throws {
        var store = RemoteHostObservationStore()
        let now = Date(timeIntervalSince1970: 100)
        let host = identity()
        let initial = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: initial, now: now, validFor: 30))

        let previousProbe = store.begin(for: host)
        let command = try XCTUnwrap(store.beginPowerCommand("restart", for: host, now: now + 1))
        XCTAssertFalse(store.canSendPower(at: now + 1))
        XCTAssertNil(store.beginPowerCommand("sleep", for: host, now: now + 1))
        let sendingProbe = store.begin(for: host)
        XCTAssertTrue(store.finishPowerCommand(.accepted, for: command, now: now + 2, observeFor: 20))
        _ = store.acceptSSHPower(.uncertain, for: previousProbe, connectionLost: true, now: now + 3, validFor: 30)
        _ = store.acceptSSHPower(.uncertain, for: sendingProbe, connectionLost: true, now: now + 4, validFor: 30)

        let earlyReady = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: earlyReady, now: now + 5, validFor: 30))
        XCTAssertFalse(store.canSendPower(at: now + 5))

        let lost = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.uncertain, for: lost, connectionLost: true, now: now + 6, validFor: 30))
        XCTAssertFalse(store.canSendPower(at: now + 6))
        let restored = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: restored, now: now + 7, validFor: 30))
        XCTAssertTrue(store.canSendPower(at: now + 7))
    }

    func testPowerCommandDeadlineUsesOnlyReadinessObservedAfterItsReply() throws {
        var store = RemoteHostObservationStore()
        let now = Date(timeIntervalSince1970: 100)
        let host = identity()
        let initial = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: initial, now: now, validFor: 60))
        let command = try XCTUnwrap(store.beginPowerCommand("sleep", for: host, now: now + 1))
        XCTAssertTrue(store.finishPowerCommand(.unconfirmed, for: command, now: now + 2, observeFor: 5))
        XCTAssertNil(store.beginPowerCommand("sleep", for: host, now: now + 3))
        store.expirePowerCommand(at: now + 8)
        XCTAssertFalse(store.canSendPower(at: now + 8))

        let fresh = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: fresh, now: now + 9, validFor: 60))
        XCTAssertTrue(store.canSendPower(at: now + 9))

        let restart = try XCTUnwrap(store.beginPowerCommand("restart", for: host, now: now + 10))
        XCTAssertTrue(store.finishPowerCommand(.accepted, for: restart, now: now + 11, observeFor: 5))
        let readyWithoutDisconnect = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: readyWithoutDisconnect, now: now + 12, validFor: 60))
        XCTAssertFalse(store.canSendPower(at: now + 12))
        store.expirePowerCommand(at: now + 17)
        XCTAssertTrue(store.canSendPower(at: now + 17))
    }

    func testPowerCommandFailureAndTargetChangeDiscardOnlyTheAffectedIntent() throws {
        var store = RemoteHostObservationStore()
        let now = Date(timeIntervalSince1970: 100)
        let host = identity()
        let initial = store.begin(for: host)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: initial, now: now, validFor: 30))
        let previousProbe = store.begin(for: host)
        let sleep = try XCTUnwrap(store.beginPowerCommand("sleep", for: host, now: now + 1))
        let changedRegistration = identity(token: "replacement", uuid: "replacement-registration")
        store.reset(to: changedRegistration)
        XCTAssertFalse(store.accept(RemoteHostObservationSnapshot(app: .ready), for: previousProbe))
        XCTAssertFalse(store.canSendPower(at: now + 2))
        XCTAssertTrue(store.finishPowerCommand(.rejected("UnsupportedS3"), for: sleep, now: now + 2, observeFor: 20))

        let restart = try XCTUnwrap(store.beginPowerCommand("restart", for: changedRegistration, now: now + 3))
        let nextHost = identity(host: "another")
        store.reset(to: nextHost)
        XCTAssertFalse(store.finishPowerCommand(.accepted, for: restart, now: now + 4, observeFor: 20))
        XCTAssertFalse(store.canSendPower(at: now + 4))
        let ready = store.begin(for: nextHost)
        XCTAssertTrue(store.acceptSSHPower(.ready, for: ready, now: now + 5, validFor: 30))
        XCTAssertTrue(store.canSendPower(at: now + 5))
    }

    func testAnonymousPairStatusIsNotAPairingOrReadinessRequirement() {
        let xml = #"<root status_code="200"><uniqueid>HOST-ID</uniqueid><PairStatus>0</PairStatus></root>"#
        XCTAssertEqual(RemoteApolloProbe.decodeServerInfo(Data(xml.utf8), expectedUUID: "host-id"), .ready)
    }

    func testDifferentMoonlightIdentityCannotLaunchAnotherHost() {
        let xml = #"<root status_code="200"><uniqueid>other-host</uniqueid><PairStatus>1</PairStatus></root>"#
        XCTAssertEqual(RemoteApolloProbe.decodeServerInfo(Data(xml.utf8), expectedUUID: "host-id"), .identityMismatch)
        XCTAssertFalse(RemoteHostObservationSnapshot(pc: .reachable, apollo: .identityMismatch).canStream)
    }

    func testMalformedOrRejectedServerInfoCannotShowStreamingReady() {
        for xml in ["<html>other webserver</html>", #"<root status_code="401"><uniqueid>host-id</uniqueid></root>"#, "<root>"] {
            XCTAssertEqual(RemoteApolloProbe.decodeServerInfo(Data(xml.utf8), expectedUUID: "host-id"), .unavailable)
        }
    }

    func testSSHRequiresTheServiceCapabilityAndMatchingPowerAcceptance() throws {
        let ready = LocalSSHPowerManager.serviceResponse(from: #"{"accepted":true,"status":"ready","user_session_ready":true,"capabilities":["status","power"]}"#)
        XCTAssertTrue(ready?.readyForPower == true)
        XCTAssertFalse(LocalSSHPowerManager.serviceResponse(from: #"{"accepted":true,"status":"ready","capabilities":["status"]}"#)?.readyForPower == true)
        let accepted = LocalSSHPowerManager.serviceResponse(from: #"{"accepted":true,"status":"accepted","action":"sleep"}"#)
        XCTAssertTrue(accepted?.acceptsPower(action: "sleep") == true)
        XCTAssertFalse(accepted?.acceptsPower(action: "shutdown") == true)
        XCTAssertThrowsError(try LocalSSHPowerManager.command(for: "sleep; shutdown"))
    }

    func testSSHHealthDistinguishesDeniedReadinessFromMissingEvidence() {
        func observation(stdout: String = "", stderr: String = "") -> RemoteSSHPowerObservation {
            LocalSSHPowerManager.HealthResult(host: "fixture", outcome: .reachable, message: "", executablePath: "", exitStatus: nil,
                authenticated: false, stdout: stdout, stderr: stderr).powerObservation
        }

        XCTAssertEqual(observation(stdout: #"{"accepted":true,"status":"ready","user_session_ready":false,"capabilities":["status","power"]}"#), .blocked)
        XCTAssertEqual(observation(stderr: "Permission denied (publickey)."), .blocked)
        XCTAssertEqual(observation(stderr: "Connection timed out"), .uncertain)
        XCTAssertEqual(observation(stdout: "incomplete response"), .uncertain)
    }

    func testProcessCacheCannotMoveBetweenHostsOrAPIPorts() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let previous = ProcessInfo.processInfo.environment["HH_REMOTE_CACHE_DIR"]
        setenv("HH_REMOTE_CACHE_DIR", directory.path, 1)
        defer {
            if let previous { setenv("HH_REMOTE_CACHE_DIR", previous, 1) }
            else { unsetenv("HH_REMOTE_CACHE_DIR") }
            try? FileManager.default.removeItem(at: directory)
        }
        let one = URL(string: "http://desktop:8000")!
        let another = URL(string: "http://other:8000")!
        let anotherPort = URL(string: "http://desktop:9000")!
        let process = try JSONDecoder().decode(RemoteProcess.self, from: Data(#"{"id":"game","name":"Host One Game"}"#.utf8))
        RemoteClientCache.saveProcesses([process], baseURL: one)
        XCTAssertEqual(RemoteClientCache.loadProcesses(baseURL: one).map(\.name), ["Host One Game"])
        XCTAssertTrue(RemoteClientCache.loadProcesses(baseURL: another).isEmpty)
        XCTAssertTrue(RemoteClientCache.loadProcesses(baseURL: anotherPort).isEmpty)
        XCTAssertTrue(RemoteClientCache.loadProcesses(baseURL: nil).isEmpty)
    }

}
