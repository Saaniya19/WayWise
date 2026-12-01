import CoreLocation
import GoogleMaps
import SwiftUI

struct GoogleMapView: UIViewRepresentable {
    let origin: PlannerPlace?
    let destination: PlannerPlace?
    let route: RouteResult?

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

        let encodedPath = route?.encodedPolyline
        if encodedPath != coordinator.encodedPath {
            coordinator.encodedPath = encodedPath
            coordinator.line.map = nil
            if let encodedPath, let path = GMSPath(fromEncodedPath: encodedPath) {
                coordinator.line.path = path
                coordinator.line.strokeWidth = 6
                coordinator.line.strokeColor = UIColor(red: 25 / 255, green: 101 / 255,
                                                        blue: 215 / 255, alpha: 1)
                coordinator.line.map = map
                let padding = UIEdgeInsets(top: 155, left: 32, bottom: 125, right: 32)
                map.animate(with: GMSCameraUpdate.fit(GMSCoordinateBounds(path: path),
                                                      with: padding))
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
        let line = GMSPolyline()
        var encodedPath: String?

        init() {
            origin.icon = GMSMarker.markerImage(with: .systemBlue)
            destination.icon = GMSMarker.markerImage(with: .systemRed)
        }
    }
}
