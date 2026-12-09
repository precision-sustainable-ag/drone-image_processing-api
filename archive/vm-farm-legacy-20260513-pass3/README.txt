Archived on 2026-05-13
Reason: Docker/VM-farm era files with no role in the current OOD Passenger deployment.
The active Python venv uses requirements.txt directly; Dockerfiles are unused.
Moved files:
- Dockerfile
- api.Dockerfile
- .dockerignore
- docker-compose.yml
- dev.requirements.txt
- prod.requirements.txt
