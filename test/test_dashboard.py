# tests/test_dashboard.py
from fastapi.testclient import TestClient
from backend.main import app

client = TestClient(app)

def test_health_endpoint():
    """Check if the backend is running properly"""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

def test_root_endpoint():
    """Check the root API response"""
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["app"] == "Usanex API"

# Note: Authentication wale tests likhna thoda complex hota hai, 
# par aap yahan basic public routes test kar sakte hain.