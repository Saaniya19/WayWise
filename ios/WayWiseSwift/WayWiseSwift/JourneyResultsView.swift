import SwiftUI

struct JourneyResultsView: View {
    let response: PlanningResponse
    let origin: String
    let destination: String
    let onSelect: (PlannedJourney) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var sort = Sort.bestMatch

    private let ink = Color(red: 0.08, green: 0.19, blue: 0.25)
    private let surface = Color(red: 0.94, green: 0.96, blue: 0.95)
    private let blue = Color(red: 0.10, green: 0.40, blue: 0.84)

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 6) {
                        endpoint(origin, color: .blue)
                        endpoint(destination, color: .red)
                    }
                    .padding(12)
                    .background(.white, in: RoundedRectangle(cornerRadius: 18))

                    HStack {
                        Text("Journey options").font(.title3.bold())
                        Spacer()
                        Text(response.journeys.count == 1 ? "1 route" : "\(response.journeys.count) routes").font(.subheadline)
                            .foregroundStyle(.secondary)
                    }

                    if response.journeys.isEmpty {
                        ContentUnavailableView(
                            "No journeys found", systemImage: "map",
                            description: Text("Go back to adjust your trip or try again.")
                        )
                    } else {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(Sort.allCases, id: \.self) { option in
                                    Button(option.rawValue) { sort = option }
                                        .font(.footnote.weight(.semibold))
                                        .padding(.horizontal, 14)
                                        .padding(.vertical, 9)
                                        .foregroundStyle(sort == option ? Color.white : ink)
                                        .background(sort == option ? ink : .white, in: Capsule())
                                        .buttonStyle(.plain)
                                }
                            }
                        }

                        ForEach(orderedJourneys) { journey in
                            NavigationLink {
                                details(journey)
                            } label: {
                                summary(journey, showChevron: true)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .padding(16)
            }
            .background(surface)
            .foregroundStyle(ink)
            .safeAreaInset(edge: .bottom) {
                if let journey = orderedJourneys.first {
                    startButton(journey)
                }
            }
            .navigationTitle("WayWise")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }

    private var orderedJourneys: [PlannedJourney] {
        switch sort {
        case .bestMatch: response.journeys
        case .fastest: response.journeys.sorted { $0.totalDurationSeconds < $1.totalDurationSeconds }
        case .leastWalking: response.journeys.sorted { $0.walkingSeconds < $1.walkingSeconds }
        }
    }

    private func endpoint(_ name: String, color: Color) -> some View {
        HStack(spacing: 10) {
            Circle().fill(color).frame(width: 10, height: 10)
            Text(name).font(.subheadline)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(10)
        .background(surface, in: RoundedRectangle(cornerRadius: 10))
    }

    private func summary(_ journey: PlannedJourney, showChevron: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            let tags = routeTags(for: journey)
            if !tags.isEmpty {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 5) {
                        ForEach(tags, id: \.self) { routeTag($0) }
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(tags, id: \.self) { routeTag($0) }
                    }
                }
            }
            Text(journey.title.uppercased()).font(.caption.bold()).foregroundStyle(.teal)
            HStack(alignment: .firstTextBaseline) {
                Text("\(clock(journey.departureTime)) – \(clock(journey.arrivalTime))")
                    .font(.subheadline.weight(.semibold))
                    .layoutPriority(1)
                Spacer(minLength: 6)
                Text(duration(journey.totalDurationSeconds)).font(.headline)
            }
            Divider()
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(journey.segments) { segment in
                        Label("\(segment.title) · \(duration(segment.durationSeconds))",
                              systemImage: icon(segment.kind))
                            .font(.caption2.weight(.medium))
                            .padding(7)
                            .background(tint(segment.kind).opacity(0.14), in: Capsule())
                    }
                }
            }
            HStack {
                Text("\(journey.transferCount) transfers · \(duration(journey.walkingSeconds)) walking")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                if showChevron {
                    Image(systemName: "chevron.right").font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .padding(14)
        .background(.white, in: RoundedRectangle(cornerRadius: 18))
        .overlay {
            RoundedRectangle(cornerRadius: 18)
                .strokeBorder(response.journeys.first?.id == journey.id
                              ? Color.teal.opacity(0.35) : ink.opacity(0.10))
                .allowsHitTesting(false)
        }
    }

    private func routeTags(for journey: PlannedJourney) -> [String] {
        let routes = response.journeys
        var tags: [String] = []
        if routes.first?.id == journey.id {
            tags.append("Best match")
        }
        if routes.count > 1 {
            if routes.min(by: { $0.totalDurationSeconds < $1.totalDurationSeconds })?.id == journey.id {
                tags.append("Fastest")
            }
            if routes.min(by: { $0.walkingSeconds < $1.walkingSeconds })?.id == journey.id {
                tags.append("Least walking")
            }
        }
        return tags
    }

    private func routeTag(_ title: String) -> some View {
        let accent: Color = title == "Best match" ? .teal : (title == "Fastest" ? blue : ink)
        return Text(title)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 7)
            .padding(.vertical, 4)
            .foregroundStyle(accent)
            .background(accent.opacity(0.10), in: Capsule())
            .fixedSize()
    }

    private func details(_ journey: PlannedJourney) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                summary(journey)
                Text("Trip timeline").font(.headline)
                VStack(spacing: 8) {
                    ForEach(journey.segments) { segment in
                        HStack(spacing: 12) {
                            Image(systemName: icon(segment.kind))
                                .foregroundStyle(tint(segment.kind))
                                .frame(width: 24)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(segment.title).font(.subheadline.weight(.semibold))
                                Text("\(clock(segment.startTime)) – \(clock(segment.endTime))")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer(minLength: 6)
                            Text(duration(segment.durationSeconds)).font(.subheadline.bold())
                        }
                        .padding(12)
                        .background(tint(segment.kind).opacity(0.11), in: RoundedRectangle(cornerRadius: 12))
                    }
                }
                .padding(12)
                .background(.white, in: RoundedRectangle(cornerRadius: 18))
            }
            .padding(16)
        }
        .background(surface)
        .navigationTitle("Route details")
        .navigationBarTitleDisplayMode(.inline)
        .safeAreaInset(edge: .bottom) { startButton(journey) }
    }

    private func startButton(_ journey: PlannedJourney) -> some View {
        Button {
            onSelect(journey)
            dismiss()
        } label: {
            Label("Start journey", systemImage: "arrow.right")
                .font(.headline)
                .foregroundStyle(.white)
                .frame(maxWidth: .infinity, minHeight: 50)
                .background(blue, in: Capsule())
        }
        .buttonStyle(.plain)
        .padding(16)
        .background(.white)
    }

    private func clock(_ timestamp: String) -> String {
        let formatter = ISO8601DateFormatter()
        let date = formatter.date(from: timestamp) ?? {
            formatter.formatOptions.insert(.withFractionalSeconds)
            return formatter.date(from: timestamp)
        }()
        return date?.formatted(.dateTime.hour().minute()) ?? "—"
    }

    private func duration(_ seconds: Int) -> String {
        let minutes = Int((Double(seconds) / 60).rounded(.up))
        if minutes < 60 { return "\(minutes) min" }
        return "\(minutes / 60)h \(minutes % 60)m"
    }

    private func icon(_ kind: String) -> String {
        switch kind {
        case "DRIVE": "car"
        case "WALK": "figure.walk"
        case "BIKE": "bicycle"
        case "TRANSIT": "tram"
        case "PARK": "parkingsign.circle"
        case "DROP_OFF": "mappin"
        default: "clock"
        }
    }

    private func tint(_ kind: String) -> Color {
        switch kind {
        case "TRANSIT": .teal
        case "DRIVE": .blue
        case "BIKE": .orange
        default: .gray
        }
    }

    private enum Sort: String, CaseIterable {
        case bestMatch = "Best match"
        case fastest = "Fastest"
        case leastWalking = "Least walking"
    }
}

#Preview("Journey results with sample data") {
    let start = "2026-12-02T16:25:00Z"
    let transfer = "2026-12-02T16:29:00Z"
    let end = "2026-12-02T17:10:00Z"
    let journey = PlannedJourney(
        id: "sample", journeyType: "WALK_TRANSIT", totalDurationSeconds: 2700,
        transferCount: 0, segments: [
            .init(id: "walk", kind: "WALK", startTime: start, endTime: transfer,
                  durationSeconds: 240, encodedPolyline: nil, transitDetails: nil),
            .init(id: "transit", kind: "TRANSIT", startTime: transfer, endTime: end,
                  durationSeconds: 2460, encodedPolyline: nil,
                  transitDetails: .init(routeShortName: "Route 30", serviceName: nil))
        ], departureTime: start, arrivalTime: end
    )
    JourneyResultsView(response: .init(journeys: [journey], isPartial: false, errors: []),
                       origin: "University of Waterloo", destination: "Conestoga Mall") { _ in }
}
