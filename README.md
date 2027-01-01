# WayWise

WayWise is a personalized multimodal journey planning application
developed as a Software Engineering Capstone project at the
University of Waterloo.

Unlike traditional navigation applications that primarily optimize
for travel time, WayWise allows users to plan journeys based on
their individual travel preferences and constraints, combining
driving, public transit, cycling, and walking within a single journey.

## Features

- Multimodal journey generation
- Customizable travel modes and constraints
- Maximum initial and final driving times
- Maximum total walking time
- Maximum number of transit transfers
- Highway avoidance
- Transit station parking
- Journey comparison and sorting
- Route visualization and detailed journey breakdowns
- Customizable travel presets

## Technology Stack

### Frontend
- Swift
- SwiftUI
- Xcode

### Backend
- Python
- FastAPI
- Pydantic
- uv (Python package and dependency management)
- pytest

### External Services and Data
- Google Maps Platform
- Google Routes API
- GTFS transit data
- Transit station and parking datasets

## Getting Started

### Prerequisites

Ensure you have the following installed:

- Git
- Python 3.9 or later
- uv
- Xcode (for iOS development)
- A Google Maps API key with the required APIs enabled

To install uv on macOS using Homebrew:

```bash
brew install uv
```

### 1. Clone the Repository

```bash
git clone https://github.com/Saaniya19/WayWise.git
cd WayWise
```

### 2. Set Up the Backend

Navigate to the backend directory:

```bash
cd backend
```

Install the project dependencies:

```bash
uv sync
```

### 3. Configure Environment Variables

Create a local environment configuration file:

```bash
cp .env.example .env
```

Open `.env` and replace the placeholder Google Maps API key
with your own key:

```env
GOOGLE_MAPS_API_KEY=your_api_key_here
```

The remaining configuration values can be left at their defaults
for local development.

Do not commit your `.env` file or API keys to the repository.

### 4. Run the Backend

From the `backend` directory, run:

```bash
uv run uvicorn app.main:app --reload
```

The backend will be available at:

http://127.0.0.1:8000

To verify that the backend is running, visit:

http://127.0.0.1:8000/health

The expected response is:

```json
{"status": "ok"}
```

### 5. Run the iOS Application

1. Open the iOS project in Xcode.
2. Select an iPhone simulator as the run destination.
3. Ensure the backend server is running.
4. Configure the frontend to use the local backend URL.
5. Build and run the application using `Cmd + R`.

## API Documentation

FastAPI automatically generates interactive API documentation.

With the backend running, visit:

- Swagger UI: http://127.0.0.1:8000/docs
- ReDoc: http://127.0.0.1:8000/redoc

These pages allow developers to explore the available endpoints,
inspect request and response schemas, and test API requests.

## Testing

To run the backend test suite, navigate to the backend directory:

```bash
cd backend
uv run pytest
```

To run a specific test file:

```bash
uv run pytest tests/<test_file>.py
```

To display more detailed test results:

```bash
uv run pytest -v
```

## Repository Structure

```text
WayWise/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── data/
│   │   ├── models/
│   │   ├── services/
│   │   └── main.py
│   ├── tests/
│   ├── .env.example
│   ├── pyproject.toml
│   └── uv.lock
└── README.md
```

## Contributing

1. Create a feature branch from the latest version of `main`.
2. Implement and test your changes.
3. Commit your changes with descriptive commit messages.
4. Open a pull request targeting `main`.
5. Obtain a team member's review before merging.

## Team

University of Waterloo — Software Engineering Capstone 2026–2027

- Alishba Alam
- Pauline Lee
- Saaniya Saraf
- Veronika Tadros
