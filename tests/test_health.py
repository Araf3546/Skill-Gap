def test_health_endpoint_returns_200(client):
    response = client.get('/health')

    assert response.status_code == 200
    payload = response.get_json()
    assert payload['status'] == 'ok'
    assert payload['redis'] in {
        'connected',
        'unavailable (degraded mode)',
    }
