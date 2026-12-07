import SwiftUI

struct TravelPreferences: Codable, Equatable {
    var initialDrive = false
    var initialBike = false
    var finalDrive = false
    var finalBike = false
    var limitsWalking = false
    var walkingMinutes = 10
    var initialDriveMinutes = 121
    var finalDriveMinutes = 121
    var initialBikeMinutes = 15
    var finalBikeMinutes = 15
    var requiresParking = true
    var limitsTransit = false
    var maxTransfers = 2

    var hasDrive: Bool { initialDrive || (limitsTransit && finalDrive) }

    var hasBike: Bool { initialBike || (limitsTransit && finalBike) }

    var isDriveOnly: Bool {
        initialDrive && !initialBike && !limitsTransit
    }

    var constraints: TravelConstraints {
        let startingBike = accessLimit(enabled: initialBike, minutes: initialBikeMinutes)
        let endingBike = accessLimit(enabled: limitsTransit && finalBike, minutes: finalBikeMinutes)
        let startingDrive = accessLimit(enabled: initialDrive, minutes: initialDriveMinutes)
        let endingDrive = accessLimit(enabled: limitsTransit && finalDrive, minutes: finalDriveMinutes)
        return TravelConstraints(
            maxWalkingSegmentMinutes: limitsWalking && walkingMinutes <= 60 ? walkingMinutes : nil,
            biking: startingBike != nil || endingBike != nil
                ? .init(maxInitialSeconds: startingBike, maxFinalSeconds: endingBike) : nil,
            driving: startingDrive != nil || endingDrive != nil
                ? .init(maxInitialSeconds: startingDrive, maxFinalSeconds: endingDrive,
                        requiresParking: requiresParking) : nil,
            transit: limitsTransit ? .init(maxTransfers: maxTransfers) : nil
        )
    }

    private func accessLimit(enabled: Bool, minutes: Int) -> TravelConstraints.TimeLimit? {
        guard enabled, minutes > 0 else { return nil }
        return minutes > 120 ? .unlimited : .seconds(minutes * 60)
    }
}

struct TravelPreferencesView: View {
    @State private var preferences: TravelPreferences
    @State private var editingModes: Bool
    let allowsBookmark: Bool
    let onCancel: () -> Void
    let onBookmark: (TravelPreferences) -> Void
    let onSave: (TravelPreferences) -> Void

    private let ink = Color(red: 0.10, green: 0.23, blue: 0.30)
    private let background = Color(red: 0.94, green: 0.96, blue: 0.95)

    init(preferences: TravelPreferences, startsInModeSelection: Bool,
         allowsBookmark: Bool, onCancel: @escaping () -> Void,
         onBookmark: @escaping (TravelPreferences) -> Void,
         onSave: @escaping (TravelPreferences) -> Void) {
        _preferences = State(initialValue: preferences)
        _editingModes = State(initialValue: startsInModeSelection)
        self.allowsBookmark = allowsBookmark
        self.onCancel = onCancel
        self.onBookmark = onBookmark
        self.onSave = onSave
    }

    var body: some View {
        Group {
            if editingModes {
                VStack(alignment: .leading, spacing: 8) {
                    modeControls
                    editorActions
                }
                .padding(12)
            } else {
                VStack(alignment: .leading, spacing: 12) {
                    ViewThatFits(in: .vertical) {
                        limitControls.fixedSize(horizontal: false, vertical: true)
                        ScrollView { limitControls }
                            .frame(maxHeight: 340, alignment: .top)
                    }

                    editorActions
                }
                .padding(.horizontal, 12)
                .padding(.top, 12)
                .padding(.bottom, 18)
            }
        }
        .foregroundStyle(ink)
        .background(.white, in: RoundedRectangle(cornerRadius: 20))
        .clipShape(RoundedRectangle(cornerRadius: 20))
    }

    private var modeControls: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Select Travel Modes").font(.headline)
                Spacer()
            }
            HStack(spacing: 6) {
                modeCard("Drive", icon: "car.fill", color: .blue,
                         selected: preferences.hasDrive) {
                    let selected = preferences.hasDrive
                    preferences.initialDrive = !selected
                    if selected { preferences.finalDrive = false }
                }
                modeCard("Bike", icon: "bicycle", color: .orange,
                         selected: preferences.hasBike) {
                    let selected = preferences.hasBike
                    preferences.initialBike = !selected
                    if selected { preferences.finalBike = false }
                }
                modeCard("Transit", icon: "tram.fill", color: .green,
                         selected: preferences.limitsTransit) {
                    preferences.limitsTransit.toggle()
                }
            }
        }
    }

    private var limitControls: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 7) {
                Spacer()
                Button("MODIFY TRANSIT MODES") {
                    editingModes = true
                }
                    .font(.caption2)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 4)
                    .background(background, in: Capsule())
                if allowsBookmark {
                    Button {
                        onBookmark(preferences)
                    } label: {
                        Image(systemName: "bookmark")
                            .font(.caption)
                            .padding(7)
                            .background(background, in: Circle())
                    }
                    .accessibilityLabel("Save preset")
                }
            }
            .buttonStyle(.plain)

            if preferences.initialDrive {
                limit("Max initial drive", icon: "car.fill", color: .blue,
                      minutes: $preferences.initialDriveMinutes, maximum: 120)
            }
            if preferences.initialBike {
                limit("Max initial bike", icon: "bicycle", color: .orange,
                      minutes: $preferences.initialBikeMinutes, maximum: 120)
            }
            if preferences.limitsTransit {
                VStack(alignment: .leading, spacing: 4) {
                    Text("TRANSIT").font(.caption2.weight(.semibold))
                    HStack {
                        Image(systemName: "tram.fill").foregroundStyle(.green)
                        Rectangle().fill(.green).frame(width: 2, height: 20)
                        Capsule().fill(.green).frame(height: 22)
                    }
                }
            }
            if preferences.limitsTransit && (preferences.finalDrive || preferences.initialDrive) {
                limit("Max final drive", icon: "car.fill", color: .blue,
                      minutes: finalLimit(enabled: $preferences.finalDrive,
                                          duration: $preferences.finalDriveMinutes), maximum: 120)
            }
            if preferences.limitsTransit && (preferences.finalBike || preferences.initialBike) {
                limit("Max final bike", icon: "bicycle", color: .orange,
                      minutes: finalLimit(enabled: $preferences.finalBike,
                                          duration: $preferences.finalBikeMinutes), maximum: 120)
            }

            Divider()
            Text("ADDITIONAL PREFERENCES").font(.caption2.weight(.semibold))
                .foregroundStyle(.secondary)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    if preferences.hasDrive {
                        chip("Parking", icon: "parkingsign.circle", color: .blue,
                             isOn: $preferences.requiresParking)
                    }
                    if preferences.limitsTransit {
                        Stepper("Max transfers: \(preferences.maxTransfers)",
                                value: $preferences.maxTransfers, in: 0...10)
                            .font(.caption)
                            .padding(7)
                            .background(Color.green.opacity(0.12), in: Capsule())
                    }
                    chip("Add walking limit", icon: "plus", color: .gray,
                         isOn: $preferences.limitsWalking)
                }
            }
            if preferences.limitsWalking {
                limit("Max walking per leg", icon: "figure.walk", color: .gray,
                      minutes: $preferences.walkingMinutes, maximum: 60)
            }
        }
    }

    private var editorActions: some View {
        HStack {
            if !editingModes {
                if allowsBookmark {
                    Button {
                        editingModes = true
                    } label: {
                        Label("Back", systemImage: "arrow.left")
                            .frame(minHeight: 44)
                    }
                } else {
                    Button("Cancel", action: onCancel)
                        .frame(minHeight: 44)
                }
            }
            Spacer()
            Button {
                if editingModes {
                    editingModes = false
                } else {
                    onSave(preferences)
                }
            } label: {
                HStack(spacing: 5) {
                    Text(editingModes ? "Next" : "Apply")
                    Image(systemName: "arrow.right")
                }
                .frame(minHeight: 44)
            }
        }
        .font(.subheadline.weight(.semibold))
        .foregroundStyle(ink)
        .buttonStyle(.plain)
    }

    private func finalLimit(enabled: Binding<Bool>, duration: Binding<Int>) -> Binding<Int> {
        Binding {
            enabled.wrappedValue ? duration.wrappedValue : 0
        } set: { value in
            duration.wrappedValue = value
            enabled.wrappedValue = value > 0
        }
    }

    private func modeCard(_ title: String, icon: String, color: Color,
                          selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 5) {
                    modeIcon(icon, color: color)
                    Text(title).fixedSize()
                }
                VStack(spacing: 3) {
                    modeIcon(icon, color: color)
                    Text(title)
                }
            }
            .font(.caption.weight(.semibold))
            .frame(maxWidth: .infinity, minHeight: 44)
            .padding(.horizontal, 4)
            .background(selected ? color.opacity(0.18) : background,
                        in: RoundedRectangle(cornerRadius: 10))
            .overlay {
                RoundedRectangle(cornerRadius: 10)
                    .strokeBorder(selected ? color : background, lineWidth: selected ? 2 : 1)
                    .allowsHitTesting(false)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }

    private func modeIcon(_ icon: String, color: Color) -> some View {
        Image(systemName: icon)
            .foregroundStyle(color)
            .frame(width: 24, height: 24)
            .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))
            .accessibilityHidden(true)
    }

    private func chip(_ title: String, icon: String, color: Color,
                      isOn: Binding<Bool>) -> some View {
        Button {
            isOn.wrappedValue.toggle()
        } label: {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
                .padding(.horizontal, 12)
                .frame(minHeight: 38)
                .foregroundStyle(isOn.wrappedValue ? Color.white : ink)
                .background(isOn.wrappedValue ? color : color.opacity(0.10),
                            in: RoundedRectangle(cornerRadius: 10))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isOn.wrappedValue ? [.isSelected] : [])
    }

    private func limit(_ title: String, icon: String, color: Color,
                       minutes: Binding<Int>, maximum: Int) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title.uppercased())
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.secondary)
            HStack(spacing: 10) {
                Image(systemName: icon).foregroundStyle(color).frame(width: 20)
                Rectangle().fill(color).frame(width: 2, height: 20)
                TravelLimitSlider(title: title, color: color, minutes: minutes, maximum: maximum)
            }
        }
    }
}

private struct TravelLimitSlider: View {
    let title: String
    let color: Color
    @Binding var minutes: Int
    let maximum: Int

    private var valueLabel: String {
        if minutes > maximum { return "\(maximum / 60)h+" }
        if minutes > 0 && minutes.isMultiple(of: 60) { return "\(minutes / 60)h" }
        return "\(minutes) min"
    }

    var body: some View {
        GeometryReader { geometry in
            let width = max(geometry.size.width, 1)
            let progress = CGFloat(min(minutes, maximum)) / CGFloat(maximum)
            let fill = min(width, max(minutes == 0 ? 0 : 65, width * progress))

            ZStack(alignment: .leading) {
                Capsule().fill(Color(red: 0.90, green: 0.92, blue: 0.93))
                if minutes > 0 {
                    Capsule().fill(color).frame(width: fill)
                    Capsule().fill(.white).frame(width: 2, height: 13)
                        .offset(x: max(0, fill - 7))
                }
                Text(valueLabel)
                    .font(.caption2.weight(.semibold).monospacedDigit())
                    .foregroundStyle(minutes == 0 ? color : .white)
                    .padding(.leading, 10)
            }
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 0).onChanged { drag in
                let position = drag.location.x / width
                minutes = position > 1 ? maximum + 1
                    : Int((min(1, max(0, position)) * CGFloat(maximum)).rounded())
            })
        }
        .frame(height: 22)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
        .accessibilityValue(valueLabel)
        .accessibilityAdjustableAction { direction in
            switch direction {
            case .increment: minutes = min(maximum + 1, minutes + 1)
            case .decrement: minutes = max(0, minutes - 1)
            @unknown default: break
            }
        }
    }
}
