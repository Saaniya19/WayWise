import Foundation

struct PlanningLocation: Encodable {
    let latitude: Double
    let longitude: Double
    let name: String
}

struct PlanningResponse: Decodable {
    let journeys: [PlannedJourney]
    let isPartial: Bool
    let errors: [PlanningIssue]
}

struct PlanningIssue: Decodable {
    let message: String
}

struct PlannedJourney: Decodable, Identifiable {
    let id: String
    let journeyType: String
    let totalDurationSeconds: Int
    let transferCount: Int
    let segments: [Segment]
    let departureTime: String
    let arrivalTime: String

    struct Segment: Decodable, Identifiable {
        let id: String
        let kind: String
        let startTime: String
        let endTime: String
        let durationSeconds: Int
        let encodedPolyline: String?
        let transitDetails: TransitDetails?

        struct TransitDetails: Decodable {
            let routeShortName: String?
            let serviceName: String?
        }

        var title: String {
            transitDetails?.routeShortName ?? transitDetails?.serviceName
                ?? kind.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    var walkingSeconds: Int {
        segments.filter { $0.kind == "WALK" }.reduce(0) { $0 + $1.durationSeconds }
    }


    var title: String {
        journeyType.split(separator: "_")
            .filter { $0 != "ONLY" }
            .map { $0.capitalized }
            .joined(separator: " + ")
    }

    var minutes: Int {
        Int((Double(totalDurationSeconds) / 60).rounded(.up))
    }
}

struct TravelConstraints: Encodable {
    var maxWalkingSegmentMinutes: Int?
    var biking: AccessLimit?
    var driving: DrivingLimit?
    var transit: TransitLimit?

    enum TimeLimit: Encodable {
        case seconds(Int)
        case unlimited

        func encode(to encoder: Encoder) throws {
            var container = encoder.singleValueContainer()
            switch self {
            case .seconds(let seconds): try container.encode(seconds)
            case .unlimited: try container.encode("NO_LIMIT")
            }
        }
    }

    struct AccessLimit: Encodable {
        let limitType = "TIME"
        let maxInitialSeconds: TimeLimit?
        let maxFinalSeconds: TimeLimit?
    }

    struct DrivingLimit: Encodable {
        let limitType = "TIME"
        let maxInitialSeconds: TimeLimit?
        let maxFinalSeconds: TimeLimit?
        let requiresParking: Bool
    }

    struct TransitLimit: Encodable {
        let maxTransfers: Int
    }
}

struct PlanningClient {
    func plan(from origin: PlanningLocation, to destination: PlanningLocation,
              constraints: TravelConstraints) async throws -> PlanningResponse {
        let configuredURL = Bundle.main.object(forInfoDictionaryKey: "WayWiseBackendURL") as? String
        #if targetEnvironment(simulator)
        let baseURL: String? = configuredURL ?? "http://localhost:8000"
        #else
        let baseURL = configuredURL
        #endif

        guard let baseURL, let url = URL(string: baseURL), let host = url.host,
              url.scheme == "https" || (url.scheme == "http" && host == "localhost") else {
            throw PlanningClientError.missingBackendURL
        }

        var request = URLRequest(url: url.appendingPathComponent("plan"), timeoutInterval: 30)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(
            Request(origin: origin, destination: destination, constraints: constraints)
        )
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let response = response as? HTTPURLResponse else {
            throw PlanningClientError.invalidResponse
        }
        guard (200..<300).contains(response.statusCode) else {
            throw PlanningClientError.httpStatus(response.statusCode)
        }
        do {
            return try JSONDecoder().decode(PlanningResponse.self, from: data)
        } catch {
            throw PlanningClientError.invalidResponse
        }
    }

    private struct Request: Encodable {
        let origin: PlanningLocation
        let destination: PlanningLocation
        let constraints: TravelConstraints
    }
}

private enum PlanningClientError: LocalizedError {
    case missingBackendURL
    case invalidResponse
    case httpStatus(Int)

    var errorDescription: String? {
        switch self {
        case .missingBackendURL:
            return "The WayWise backend address is missing or invalid."
        case .invalidResponse:
            return "WayWise returned an unexpected response."
        case .httpStatus(let status):
            return "WayWise couldn’t plan this trip (HTTP \(status)). Try again."
        }
    }
}
