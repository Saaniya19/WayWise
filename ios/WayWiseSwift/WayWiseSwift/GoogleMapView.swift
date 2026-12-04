import CoreLocation
import GoogleMaps
import SwiftUI

struct GoogleMapView: UIViewRepresentable {
    let origin: PlannerPlace?
    let destination: PlannerPlace?
    let encodedPolylines: [String]

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> GMSMapView {
        let options = GMSMapViewOptions()
        options.camera = GMSCameraPosition.camera(withLatitude: 43.485,
                                                  longitude: -80.536, zoom: 12.5)
        return GMSMapView(options: options)
    }

    func updateUIView(_ map: GMSMapView, context: Context) {
        let coordinator = context.coordinator
        let places = [origin, destination]
        let markers = [coordinator.origin, coordinator.destination]
        var locationsChanged = false

        for (place, marker) in zip(places, markers) {
            guard let place else {
                locationsChanged = locationsChanged || marker.map != nil
                marker.map = nil
                continue
            }
            locationsChanged = locationsChanged || marker.map == nil
                || marker.position.latitude != place.coordinate.latitude
                || marker.position.longitude != place.coordinate.longitude
            marker.position = place.coordinate
            marker.title = place.name
            marker.map = map
        }

        if encodedPolylines != coordinator.encodedPolylines {
            coordinator.encodedPolylines = encodedPolylines
            coordinator.lines.forEach { $0.map = nil }
            var bounds = GMSCoordinateBounds()

            coordinator.lines = encodedPolylines.compactMap { encoded in
                guard let path = GMSPath(fromEncodedPath: encoded), path.count() > 1 else { return nil }
                bounds = bounds.includingPath(path)
                let line = GMSPolyline(path: path)
                line.strokeWidth = 6
                line.strokeColor = UIColor(red: 25 / 255, green: 101 / 255,
                                           blue: 215 / 255, alpha: 1)
                line.map = map
                return line
            }

            if !coordinator.lines.isEmpty {
                let padding = UIEdgeInsets(top: 155, left: 32, bottom: 125, right: 32)
                map.animate(with: GMSCameraUpdate.fit(bounds, with: padding))
                return
            }
        }

        if locationsChanged, let center = destination?.coordinate ?? origin?.coordinate {
            map.animate(toLocation: center)
        }
    }

    final class Coordinator {
        let origin = GMSMarker()
        let destination = GMSMarker()
        var lines: [GMSPolyline] = []
        var encodedPolylines: [String] = []

        init() {
            origin.icon = GMSMarker.markerImage(with: .systemBlue)
            destination.icon = GMSMarker.markerImage(with: .systemRed)
        }
    }
}
