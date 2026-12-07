# drone-image_processing-api
This is the codebase for the backend of drone image processing tool (app 2)

## Tech stack
- API: Flask
- Database: mongodb

### Prod setup
> Legacy installation instructions below are not intended for the Atlas/Ceres sandbox deployment. Do not execute `run.sh` on shared HPC systems.
- Clone the repo
- Execute `./run.sh`
> `run.sh` will create and configure both the frontend (https://github.com/precision-sustainable-ag/drone-image-manipulation) and the backend 

### Dev/Test setup
- Create a python 3.9 virtual env
- Install the required libaries using requirements.txt (`pip install -r requirements.txt`)
- Supply runtime configuration using the [viewer API configuration contract](docs/viewer-api-config.md). Do not put credentials in tracked files.
- Get dev data from Jinam
    - Copy flight data to your local flight data storage location
    - Import the corresponding database entries to your database collection

> Needs work - adding command comments for reference
```
docker compose --profile dev up --build --force-recreate --remove-orphans
docker compose --profile dev up -d --build --force-recreate --remove-orphans (detached mode)
docker compose --profile dev down
```