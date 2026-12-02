import MapKit
import SwiftUI

struct PlannerPlace {
    let name: String
    let coordinate: CLLocationCoordinate2D

    var planningLocation: PlanningLocation {
        PlanningLocation(latitude: coordinate.latitude, longitude: coordinate.longitude, name: name)
    }
}

struct PlannerScreen: View {
    @State private var travelPreferences = TravelPreferences()
    @State private var showsTravelPreferences = false
    @State private var origin: PlannerPlace?
    @State private var destination: PlannerPlace?
    @State private var selectedJourney: PlannedJourney?
    @State private var planningResponse: PlanningResponse?
    @State private var showsJourneys = false
    @State private var activeField: TripField?
    @State private var searchSeed = ""
    @State private var isLoading = false
    @State private var routeError: String?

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

                    Button {
                        showsTravelPreferences = true
                    } label: {
                        Label("Travel preferences", systemImage: "slider.horizontal.3")
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 12)
                            .frame(minHeight: 40)
                            .background(.white, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(heading)
                    .disabled(isLoading)

                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            chip("Daily Commute") { selectCommute() }
                            chip("Gym") { openSearch(.destination, seed: "Gym") }
                            chip("Weekend") { openSearch(.destination) }
                        }
                        .padding(.leading, 7)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                VStack(spacing: 10) {
                    if let routeError {
                        Text(routeError)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    } else if let selectedJourney {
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
                                Label("Find journeys", systemImage: "arrow.right")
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
                    .accessibilityLabel(isLoading ? "Finding journey" : "Find journeys")
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(.white)
            }
            .sheet(item: $activeField) { field in
                PlaceSearchScreen(title: field.title, initialQuery: searchSeed) { place in
                    switch field {
                    case .origin: origin = place
                    case .destination: destination = place
                    }
                    activeField = nil
                    clearJourneyResults()
                }
            }
            .sheet(isPresented: $showsJourneys) {
                if let planningResponse, let origin, let destination {
                    JourneyResultsView(response: planningResponse,
                                       origin: origin.name, destination: destination.name) { journey in
                        selectedJourney = journey
                    }
                }
            }
            .sheet(isPresented: $showsTravelPreferences) {
                TravelPreferencesView(preferences: travelPreferences) { updated in
                    guard updated != travelPreferences else { return }
                    travelPreferences = updated
                    selectedJourney = nil
                    planningResponse = nil
                    routeError = nil
                }
            }
            .preferredColorScheme(.light)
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

    private func chip(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Color(red: 80 / 255, green: 100 / 255, blue: 118 / 255))
                .padding(.horizontal, 12)
                .frame(height: 29)
                .background(.white, in: Capsule())
                .overlay { Capsule().strokeBorder(Color(red: 0.81, green: 0.84, blue: 0.87)) }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(isLoading)
    }

    private func openSearch(_ field: TripField, seed: String = "") {
        searchSeed = seed
        activeField = field
    }

    private func selectCommute() {
        let start = PlannerPlace(name: "University of Waterloo",
                                 coordinate: .init(latitude: 43.4723, longitude: -80.5449))
        let end = PlannerPlace(name: "Conestoga Mall",
                               coordinate: .init(latitude: 43.4977, longitude: -80.5273))
        origin = start
        destination = end
        clearJourneyResults()
    }

    private func clearJourneyResults() {
        selectedJourney = nil
        planningResponse = nil
        routeError = nil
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

        routeError = nil
        let constraints = travelPreferences.constraints
        isLoading = true
        Task {
            defer { isLoading = false }
            do {
                let response = try await PlanningClient().plan(
                    from: origin.planningLocation, to: destination.planningLocation,
                    constraints: constraints
                )
                planningResponse = response
                showsJourneys = true
            } catch let error as URLError where error.code == .cannotConnectToHost
                || error.code == .cannotFindHost || error.code == .timedOut {
                routeError = "Couldn’t reach WayWise. Check that the backend is running and try again."
            } catch {
                routeError = error.localizedDescription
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
