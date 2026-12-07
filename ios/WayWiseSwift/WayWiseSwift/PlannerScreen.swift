import MapKit
import SwiftUI

struct PlannerPlace {
    let name: String
    let coordinate: CLLocationCoordinate2D

    var planningLocation: PlanningLocation {
        PlanningLocation(latitude: coordinate.latitude, longitude: coordinate.longitude, name: name)
    }
}

private struct TripPreset: Identifiable {
    var id = UUID()
    let name: String
    let origin: Place
    let destination: Place
    let preferences: TravelPreferences

    struct Place {
        let name: String
        let latitude: Double
        let longitude: Double

        init(_ place: PlannerPlace) {
            name = place.name
            latitude = place.coordinate.latitude
            longitude = place.coordinate.longitude
        }

        var place: PlannerPlace {
            PlannerPlace(name: name, coordinate: .init(latitude: latitude, longitude: longitude))
        }
    }
}

struct PlannerScreen: View {
    @State private var travelPreferences = TravelPreferences()
    @State private var presets: [TripPreset] = []
    @State private var presetName = ""
    @State private var showsPresetName = false
    @State private var addingPreset = false
    @State private var pickedPresetEndpoint = false
    @State private var activePresetID: UUID?
    @State private var tripBeforePreset: TripDraft?
    @State private var presetSetupStart: (trip: TripDraft, presetID: UUID?)?
    @State private var preferencesStep: PreferencesStep = .modes

    private struct TripDraft {
        let origin: PlannerPlace?
        let destination: PlannerPlace?
        let preferences: TravelPreferences
        let step: PreferencesStep
    }

    private enum PreferencesStep {
        case modes, limits, collapsed
    }

    @State private var origin: PlannerPlace?
    @State private var destination: PlannerPlace?
    @State private var selectedJourney: PlannedJourney?
    @State private var planningResponse: PlanningResponse?
    @State private var showsJourneys = false
    @State private var activeField: TripField?
    @State private var searchSeed = ""
    @State private var isLoading = false
    @State private var canRetryPlanning = false

    private let heading = Color(red: 24 / 255, green: 47 / 255, blue: 68 / 255)
    private let blue = Color(red: 25 / 255, green: 101 / 255, blue: 215 / 255)

    private var mapPolylines: [String] {
        selectedJourney?.segments.compactMap(\.encodedPolyline) ?? []
    }

    var body: some View {
        GoogleMapView(origin: origin, destination: destination,
                      encodedPolylines: mapPolylines)
            .ignoresSafeArea()
            .safeAreaInset(edge: .top, spacing: 0) {
                VStack(alignment: .leading, spacing: 10) {
                    Text("WayWise")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(heading)
                        .padding(.leading, 7)

                    VStack(spacing: 4) {
                        addressRow(.origin, place: origin, color: .blue)
                        Divider().padding(.leading, 42).padding(.trailing, 10)
                        addressRow(.destination, place: destination, color: .red)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)
                    .background(.white, in: RoundedRectangle(cornerRadius: 20))
                    .overlay {
                        RoundedRectangle(cornerRadius: 20)
                            .strokeBorder(Color(red: 0.91, green: 0.93, blue: 0.95))
                    }

                    presetBar

                    switch preferencesStep {
                    case .modes:
                        travelModesCard
                    case .limits:
                        TravelPreferencesView(preferences: travelPreferences,
                                              startsInModeSelection: addingPreset,
                                              allowsBookmark: !addingPreset,
                                              onCancel: {
                            if addingPreset {
                                cancelPresetSetup()
                            } else {
                                preferencesStep = .collapsed
                            }
                        }, onBookmark: { updated in
                            rememberTripBeforePreset()
                            if addingPreset { return }
                            applyPreferences(updated)
                            if origin == nil || destination == nil {
                                addingPreset = true
                                advancePresetSetup()
                            } else {
                                askForPresetName()
                            }
                        }) { updated in
                            applyPreferences(updated)
                            if addingPreset { askForPresetName() }
                        }
                        .id(addingPreset)
                    case .collapsed:
                        preferencesSummary
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                VStack(spacing: 10) {
                    if let selectedJourney {
                        Text("\(selectedJourney.minutes) min · \(selectedJourney.title)")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(heading)
                    }

                    Button {
                        findJourney()
                    } label: {
                        Group {
                            if isLoading {
                                ProgressView().tint(.white)
                            } else {
                                Label(canRetryPlanning ? "Try again" : "Find journeys", systemImage: "arrow.right")
                                    .labelStyle(TrailingIconLabelStyle())
                                    .font(.system(size: 16, weight: .bold))
                            }
                        }
                        .foregroundStyle(.white)
                        .frame(maxWidth: .infinity)
                        .frame(height: 52)
                        .background(blue, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(isLoading)
                    .disabled(addingPreset)
                    .accessibilityLabel(isLoading ? "Finding journey" : (canRetryPlanning ? "Try again" : "Find journeys"))
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(.white)
            }
            .sheet(item: $activeField, onDismiss: continueAddingPreset) { field in
                PlaceSearchScreen(title: field.title, initialQuery: searchSeed) { place in
                    switch field {
                    case .origin: origin = place
                    case .destination: destination = place
                    }
                    pickedPresetEndpoint = addingPreset
                    activeField = nil
                    if !addingPreset {
                        activePresetID = nil
                        tripBeforePreset = nil
                    }
                    clearJourneyResults()
                }
            }
            .fullScreenCover(isPresented: $showsJourneys) {
                if let planningResponse, let origin, let destination {
                    JourneyResultsView(response: planningResponse,
                                       origin: origin.name, destination: destination.name) { journey in
                        selectedJourney = journey
                    }
                }
            }
            .alert("Add preset", isPresented: $showsPresetName) {
                TextField("Preset name", text: $presetName)
                Button("Cancel", role: .cancel, action: cancelPresetSetup)
                Button("Add") { addPreset() }
                    .disabled(presetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .preferredColorScheme(.light)
    }

    private var controlsBorder: Color {
        Color(red: 0.88, green: 0.92, blue: 0.94)
    }

    private var travelModesCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Select Travel Modes")
                .font(.headline)
                .accessibilityAddTraits(.isHeader)

            HStack(spacing: 6) {
                modeTile("Drive", icon: "car.fill", tint: .blue,
                         selected: travelPreferences.hasDrive) {
                    let enabled = travelPreferences.hasDrive
                    travelPreferences.initialDrive = !enabled
                    travelPreferences.finalDrive = false
                }
                modeTile("Bike", icon: "bicycle", tint: .orange,
                         selected: travelPreferences.hasBike) {
                    let enabled = travelPreferences.hasBike
                    travelPreferences.initialBike = !enabled
                    travelPreferences.finalBike = false
                }
                modeTile("Transit", icon: "tram.fill", tint: .green,
                         selected: travelPreferences.limitsTransit) {
                    travelPreferences.limitsTransit.toggle()
                }
            }

            Button {
                preferencesStep = .limits
            } label: {
                HStack(spacing: 5) {
                    Text("Next")
                    Image(systemName: "arrow.right")
                }
                .font(.subheadline.weight(.semibold))
                .padding(.leading, 12)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity, alignment: .trailing)
        }
        .foregroundStyle(heading)
        .padding(.horizontal, 12)
        .padding(.top, 12)
        .background(.white, in: RoundedRectangle(cornerRadius: 20))
        .overlay {
            RoundedRectangle(cornerRadius: 20)
                .strokeBorder(controlsBorder)
                .allowsHitTesting(false)
        }
        .disabled(isLoading)
    }

    private func modeTile(_ title: String, icon: String, tint: Color,
                          selected: Bool, action: @escaping () -> Void) -> some View {
        Button {
            action()
            activePresetID = nil
            clearJourneyResults()
        } label: {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 5) {
                    modeIcon(icon, tint: tint)
                    Text(title).fixedSize()
                }
                VStack(spacing: 3) {
                    modeIcon(icon, tint: tint)
                    Text(title)
                }
            }
            .font(.subheadline.weight(.semibold))
            .frame(maxWidth: .infinity, minHeight: 44)
            .padding(.horizontal, 4)
            .background(selected ? tint.opacity(0.14) : Color(red: 0.97, green: 0.98, blue: 0.98),
                        in: RoundedRectangle(cornerRadius: 12))
            .overlay {
                RoundedRectangle(cornerRadius: 12)
                    .strokeBorder(selected ? tint : controlsBorder, lineWidth: selected ? 2 : 1)
                    .allowsHitTesting(false)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }

    private func modeIcon(_ icon: String, tint: Color) -> some View {
        Image(systemName: icon)
            .font(.footnote.weight(.semibold))
            .foregroundStyle(tint)
            .frame(width: 26, height: 26)
            .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 7))
            .accessibilityHidden(true)
    }

    private func addressRow(_ field: TripField, place: PlannerPlace?, color: Color) -> some View {
        Button {
            openSearch(field)
        } label: {
            HStack(spacing: 12) {
                Circle()
                    .fill(color)
                    .frame(width: 13, height: 13)
                Text(place?.name ?? field.title)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(Color(red: 82 / 255, green: 98 / 255, blue: 113 / 255))
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 16)
            .frame(minHeight: 44)
            .background(Color(red: 0.97, green: 0.98, blue: 0.98),
                        in: RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .disabled(isLoading)
    }

    private var presetBar: some View {
        ViewThatFits(in: .horizontal) {
            presetButtons.fixedSize(horizontal: true, vertical: false)
            ScrollView(.horizontal, showsIndicators: false) { presetButtons }
        }
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 8)
        .background(.white, in: RoundedRectangle(cornerRadius: 16))
        .disabled(isLoading || addingPreset)
    }

    private var presetButtons: some View {
        HStack(spacing: 8) {
            ForEach(presets) { preset in
                Button {
                    if activePresetID == preset.id {
                        deselectPreset()
                        return
                    }
                    rememberTripBeforePreset()
                    origin = preset.origin.place
                    destination = preset.destination.place
                    travelPreferences = preset.preferences
                    activePresetID = preset.id
                    preferencesStep = .collapsed
                    clearJourneyResults()
                } label: {
                    Text(preset.name)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .frame(maxWidth: 160)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        .foregroundStyle(activePresetID == preset.id ? Color.white : heading)
                        .background(activePresetID == preset.id ? heading : Color.white, in: Capsule())
                        .overlay { Capsule().strokeBorder(controlsBorder) }
                        .frame(minHeight: 44)
                }
                .accessibilityAddTraits(activePresetID == preset.id ? [.isSelected] : [])
            }

            Button(action: beginNewPreset) {
                Label("Add preset", systemImage: "plus")
                    .padding(.horizontal, 12)
                    .frame(minHeight: 44)
            }
        }
        .font(.subheadline.weight(.medium))
        .foregroundStyle(heading)
        .buttonStyle(.plain)
    }

    private func beginNewPreset() {
        presetSetupStart = (TripDraft(origin: origin, destination: destination,
                                      preferences: travelPreferences, step: preferencesStep),
                            activePresetID)
        rememberTripBeforePreset()
        activePresetID = nil
        origin = nil
        destination = nil
        travelPreferences = TravelPreferences()
        clearJourneyResults()
        addingPreset = true
        advancePresetSetup()
    }

    private func cancelPresetSetup() {
        addingPreset = false
        if let start = presetSetupStart {
            origin = start.trip.origin
            destination = start.trip.destination
            travelPreferences = start.trip.preferences
            preferencesStep = start.trip.step
            activePresetID = start.presetID
        } else {
            preferencesStep = .collapsed
        }
        presetSetupStart = nil
        if activePresetID == nil { tripBeforePreset = nil }
        clearJourneyResults()
    }

    private func rememberTripBeforePreset() {
        guard activePresetID == nil, tripBeforePreset == nil else { return }
        tripBeforePreset = TripDraft(origin: origin, destination: destination,
                                     preferences: travelPreferences, step: preferencesStep)
    }

    private func deselectPreset() {
        origin = tripBeforePreset?.origin
        destination = tripBeforePreset?.destination
        travelPreferences = tripBeforePreset?.preferences ?? TravelPreferences()
        preferencesStep = tripBeforePreset?.step ?? .modes
        tripBeforePreset = nil
        activePresetID = nil
        addingPreset = false
        clearJourneyResults()
    }

    private func continueAddingPreset() {
        guard addingPreset else { return }
        guard pickedPresetEndpoint else {
            cancelPresetSetup()
            return
        }
        pickedPresetEndpoint = false
        advancePresetSetup()
    }

    private func advancePresetSetup() {
        if origin == nil {
            openSearch(.origin)
        } else if destination == nil {
            openSearch(.destination)
        } else {
            preferencesStep = .limits
        }
    }

    private func askForPresetName() {
        addingPreset = false
        presetName = ""
        showsPresetName = true
    }

    private func applyPreferences(_ updated: TravelPreferences) {
        if updated != travelPreferences {
            travelPreferences = updated
            if activePresetID != nil && !addingPreset {
                tripBeforePreset = nil
            }
            activePresetID = nil
            clearJourneyResults()
        }
        preferencesStep = .collapsed
    }

    private func addPreset() {
        let name = presetName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let origin, let destination, !name.isEmpty else { return }
        let preset = TripPreset(name: name, origin: .init(origin), destination: .init(destination),
                                preferences: travelPreferences)
        presets.append(preset)
        presetSetupStart = nil
        activePresetID = preset.id
    }

    private var preferencesSummary: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 7) {
                HStack(spacing: 0) {
                    if travelPreferences.initialDrive { summarySegment("car.fill", travelPreferences.initialDriveMinutes, .blue) }
                    if travelPreferences.initialBike { summarySegment("bicycle", travelPreferences.initialBikeMinutes, .orange) }
                    if travelPreferences.limitsTransit { summarySegment("tram.fill", nil, .green) }
                    if travelPreferences.limitsTransit && travelPreferences.finalDrive { summarySegment("car.fill", travelPreferences.finalDriveMinutes, .blue) }
                    if travelPreferences.limitsTransit && travelPreferences.finalBike { summarySegment("bicycle", travelPreferences.finalBikeMinutes, .orange) }
                }
                .clipShape(RoundedRectangle(cornerRadius: 10))
                .frame(maxWidth: .infinity, alignment: .leading)

                Button {
                    preferencesStep = .limits
                } label: {
                    Image(systemName: "pencil")
                        .foregroundStyle(.white)
                        .frame(width: 44, height: 44)
                        .background(heading, in: RoundedRectangle(cornerRadius: 11))
                }
                .accessibilityLabel("Edit travel preferences")
            }
            HStack(spacing: 4) {
                if travelPreferences.initialDrive && travelPreferences.requiresParking && travelPreferences.limitsTransit {
                    Image(systemName: "parkingsign.circle").modifier(PreferenceBadge(tint: .blue))
                }
                if travelPreferences.limitsTransit {
                    Text("≤\(travelPreferences.maxTransfers)").modifier(PreferenceBadge(tint: .green))
                }
                if travelPreferences.limitsWalking {
                    Label("\(travelPreferences.walkingMinutes > 60 ? "1h+" : "\(travelPreferences.walkingMinutes)m")",
                          systemImage: "figure.walk")
                        .modifier(PreferenceBadge(tint: .gray))
                }
                Button {
                    preferencesStep = .limits
                } label: {
                    Image(systemName: "plus")
                        .foregroundStyle(heading)
                        .padding(6)
                        .background(.white, in: Capsule())
                }
                .accessibilityLabel("Additional preferences")
            }
        }
        .buttonStyle(.plain)
        .disabled(isLoading)
    }

    private struct PreferenceBadge: ViewModifier {
        let tint: Color

        func body(content: Content) -> some View {
            content.font(.caption2.weight(.semibold))
                .padding(.horizontal, 7).padding(.vertical, 5)
                .foregroundStyle(.white)
                .background(tint, in: Capsule())
        }
    }

    private func summarySegment(_ icon: String, _ minutes: Int?, _ tint: Color) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                Image(systemName: icon)
                if let minutes { Text(minutes > 120 ? "2h+" : "\(minutes)m").fixedSize() }
            }
            Image(systemName: icon)
        }
        .font(.caption.weight(.semibold))
        .frame(maxWidth: .infinity, minHeight: 40)
        .foregroundStyle(.white)
        .background(tint)
    }

    private func openSearch(_ field: TripField, seed: String = "") {
        searchSeed = seed
        activeField = field
    }

    private func clearJourneyResults() {
        selectedJourney = nil
        planningResponse = nil
        canRetryPlanning = false
    }

    private func findJourney() {
        guard let origin else {
            openSearch(.origin)
            return
        }
        guard let destination else {
            openSearch(.destination)
            return
        }

        canRetryPlanning = false
        let constraints = travelPreferences.constraints
        let driveOnly = travelPreferences.isDriveOnly
        isLoading = true
        Task {
            defer { isLoading = false }
            do {
                let response = try await PlanningClient().plan(
                    from: origin.planningLocation, to: destination.planningLocation,
                    constraints: constraints
                )
                planningResponse = driveOnly
                    ? PlanningResponse(journeys: response.journeys.filter { $0.journeyType == "DRIVE_ONLY" },
                                       isPartial: response.isPartial, errors: response.errors)
                    : response
                showsJourneys = true
            } catch {
                canRetryPlanning = true
            }
        }
    }

    private enum TripField: String, Identifiable {
        case origin, destination

        var id: Self { self }
        var title: String { self == .origin ? "Choose starting point" : "Where to?" }
    }
}

private struct TrailingIconLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 5) {
            configuration.title
            configuration.icon
        }
    }
}

private struct PlaceSearchScreen: View {
    @Environment(\.dismiss) private var dismiss
    @State private var query: String
    @State private var results: [MKMapItem] = []
    @State private var status: String?
    @State private var searchTask: Task<Void, Never>?

    let title: String
    let onSelect: (PlannerPlace) -> Void

    init(title: String, initialQuery: String, onSelect: @escaping (PlannerPlace) -> Void) {
        self.title = title
        self.onSelect = onSelect
        _query = State(initialValue: initialQuery)
    }

    var body: some View {
        NavigationStack {
            List {
                TextField("Search for a place or address", text: $query)
                    .submitLabel(.search)
                    .onSubmit(search)

                if let status {
                    Text(status).foregroundStyle(.secondary)
                }

                ForEach(results.indices, id: \.self) { index in
                    let item = results[index]
                    Button {
                        onSelect(PlannerPlace(name: item.name ?? query,
                                              coordinate: item.location.coordinate))
                    } label: {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(item.name ?? query)
                            if let address = item.address?.shortAddress {
                                Text(address).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Search", action: search)
                        .disabled(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onAppear { search() }
            .onDisappear { searchTask?.cancel() }
        }
    }

    private func search() {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty else { return }
        searchTask?.cancel()
        results = []
        status = "Searching…"
        searchTask = Task {
            let request = MKLocalSearch.Request()
            request.naturalLanguageQuery = term
            request.region = MKCoordinateRegion(
                center: .init(latitude: 43.485, longitude: -80.536),
                latitudinalMeters: 25_000, longitudinalMeters: 25_000
            )
            do {
                let response = try await MKLocalSearch(request: request).start()
                guard !Task.isCancelled else { return }
                results = response.mapItems
                status = results.isEmpty ? "No places found." : nil
            } catch {
                guard !Task.isCancelled else { return }
                status = "Search couldn’t complete. Try again."
            }
        }
    }
}
