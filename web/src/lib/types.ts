export interface LatLng {
  lat: number;
  lng: number;
}

export interface PlaceResult {
  id: string;
  name: string;
  address: string;
  location: LatLng;
}

export interface ManeuverStep {
  location: LatLng;
  instruction: string;
  distanceMeters: number;
  maneuver: string;
}

export interface RouteData {
  destinationName: string;
  destination: LatLng;
  points: LatLng[];
  steps: ManeuverStep[];
  distanceMeters: number;
  durationSeconds: number;
}

export type IntentAction =
  | "navigate"
  | "search"
  | "cancel"
  | "recenter"
  | "eta"
  | "unknown";

export interface Intent {
  action: IntentAction;
  query?: string;
  placeId?: string;
  confidence?: number;
  reply?: string;
}
