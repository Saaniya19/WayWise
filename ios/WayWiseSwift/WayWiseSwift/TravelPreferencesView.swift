import SwiftUI

struct TravelPreferences: Equatable {
    var initialDrive = false
    var initialBike = false
    var finalDrive = false
    var finalBike = false
    var limitsWalking = false
    var walkingMinutes = 10
    var initialDriveMinutes = 20
    var finalDriveMinutes = 15
    var initialBikeMinutes = 15
    var finalBikeMinutes = 15
    var requiresParking = true
    var limitsTransit = false
    var maxTransfers = 2

    var constraints: TravelConstraints {
        TravelConstraints(
            maxWalkingSegmentMinutes: limitsWalking ? min(walkingMinutes, 60) : nil,
            biking: initialBike || finalBike
                ? .init(maxInitialSeconds: initialBike ? min(initialBikeMinutes, 120) * 60 : nil,
                        maxFinalSeconds: finalBike ? min(finalBikeMinutes, 120) * 60 : nil)
                : nil,
            driving: initialDrive || finalDrive
                ? .init(maxInitialSeconds: initialDrive ? min(initialDriveMinutes, 120) * 60 : nil,
                        maxFinalSeconds: finalDrive ? min(finalDriveMinutes, 120) * 60 : nil,
                        requiresParking: requiresParking)
                : nil,
            transit: limitsTransit ? .init(maxTransfers: maxTransfers) : nil
        )
    }
}

struct TravelPreferencesView: View {
    @Environment(\.dismiss) private var dismiss
    @State private var preferences: TravelPreferences
    @State private var editingModes = true
    let onSave: (TravelPreferences) -> Void

    private let ink = Color(red: 0.10, green: 0.23, blue: 0.30)
    private let background = Color(red: 0.94, green: 0.96, blue: 0.95)

    init(preferences: TravelPreferences, onSave: @escaping (TravelPreferences) -> Void) {
        _preferences = State(initialValue: preferences)
        self.onSave = onSave
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text(editingModes ? "Select Travel Modes" : "Travel preferences")
                        .font(.headline)
                    Spacer()
                    Button("Cancel") { dismiss() }
                        .font(.subheadline)
                }

                if editingModes {
                    modeRow("INITIAL", detail: "Before transit") {
                        chip("Drive", icon: "car.fill", color: .blue, isOn: $preferences.initialDrive)
                        chip("Bike", icon: "bicycle", color: .orange, isOn: $preferences.initialBike)
                    }
                    modeRow("TRANSIT") {
                        chip("Transit", icon: "tram.fill", color: .green, isOn: $preferences.limitsTransit)
                    }
                    modeRow("FINAL", detail: "After transit") {
                        chip("Drive", icon: "car.fill", color: .blue, isOn: $preferences.finalDrive)
                        chip("Bike", icon: "bicycle", color: .orange, isOn: $preferences.finalBike)
                    }
                } else {
                    Button("Modify travel modes") { editingModes = true }
                        .font(.caption.weight(.semibold))
                        .padding(7)
                        .background(background, in: Capsule())

                    HStack {
                        Text("TRAVEL LIMITS").font(.caption2.weight(.semibold))
                        Spacer()
                        Image(systemName: "arrow.left.and.right").font(.caption)
                    }
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)

                    ScrollView(.horizontal) {
                        HStack(alignment: .top, spacing: 10) {
                            if preferences.initialDrive {
                                limit("Max initial drive", icon: "car.fill", color: .blue,
                                      minutes: $preferences.initialDriveMinutes, maximum: 120)
                            }
                            if preferences.initialBike {
                                limit("Max initial bike", icon: "bicycle", color: .orange,
                                      minutes: $preferences.initialBikeMinutes, maximum: 120)
                            }
                            if preferences.finalDrive {
                                limit("Max final drive", icon: "car.fill", color: .blue,
                                      minutes: $preferences.finalDriveMinutes, maximum: 120)
                            }
                            if preferences.finalBike {
                                limit("Max final bike", icon: "bicycle", color: .orange,
                                      minutes: $preferences.finalBikeMinutes, maximum: 120)
                            }
                            if preferences.limitsWalking {
                                limit("Max walking per leg", icon: "figure.walk", color: .gray,
                                      minutes: $preferences.walkingMinutes, maximum: 60)
                            }
                        }
                    }

                    Divider()
                    Text("ADDITIONAL PREFERENCES").font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            chip("Walking limit", icon: "figure.walk", color: .gray,
                                 isOn: $preferences.limitsWalking)
                            if preferences.initialDrive || preferences.finalDrive {
                                chip("Require parking", icon: "parkingsign.circle", color: .blue,
                                     isOn: $preferences.requiresParking)
                            }
                        }
                    }
                    if preferences.limitsTransit {
                        Stepper("Max transfers: \(preferences.maxTransfers)",
                                value: $preferences.maxTransfers, in: 0...10)
                            .font(.subheadline)
                            .padding(10)
                            .background(Color.green.opacity(0.09), in: RoundedRectangle(cornerRadius: 12))
                    }
                }

                Button {
                    if editingModes {
                        editingModes = false
                    } else {
                        onSave(preferences)
                        dismiss()
                    }
                } label: {
                    Label(editingModes ? "Next" : "Apply", systemImage: "arrow.right")
                        .font(.subheadline.bold())
                        .foregroundStyle(.white)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(.blue, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            .padding(16)
            .background(.white, in: RoundedRectangle(cornerRadius: 20))
            .padding(14)
        }
        .foregroundStyle(ink)
        .background(background)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func modeRow(_ title: String, detail: String? = nil,
                         @ViewBuilder chips: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text(title).font(.caption2.weight(.semibold))
                if let detail { Text(detail).font(.caption2).foregroundStyle(.secondary) }
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8, content: chips)
            }
        }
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
        VStack(alignment: .leading, spacing: 8) {
            Label(title, systemImage: icon)
                .font(.caption.weight(.semibold))
                .foregroundStyle(color)
            TravelLimitSlider(title: title, color: color, minutes: minutes, maximum: maximum)
        }
        .padding(12)
        .frame(width: 232)
        .background(background, in: RoundedRectangle(cornerRadius: 12))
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
        VStack(alignment: .leading, spacing: 4) {
            Text(valueLabel)
                .font(.caption.weight(.semibold).monospacedDigit())
                .foregroundStyle(color)
            GeometryReader { geometry in
                let width = max(geometry.size.width - 28, 1)
                let position = width * CGFloat(min(minutes, maximum)) / CGFloat(maximum)

                ZStack(alignment: .leading) {
                    Capsule().fill(color.opacity(0.13)).frame(width: width, height: 10)
                    Capsule().fill(color).frame(width: position, height: 10)
                    Circle().fill(color)
                        .overlay { Circle().strokeBorder(.white, lineWidth: 2) }
                        .frame(width: 20, height: 20)
                        .offset(x: position - 10)
                }
                .padding(.leading, 10)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                .contentShape(Rectangle())
                .highPriorityGesture(DragGesture(minimumDistance: 0).onChanged { drag in
                    let progress = (drag.location.x - 10) / width
                    if progress > 1 {
                        minutes = maximum + 1
                    } else {
                        minutes = min(maximum, Int((max(0, progress) * CGFloat(maximum)).rounded()))
                    }
                })
            }
            .frame(height: 32)
        }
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
