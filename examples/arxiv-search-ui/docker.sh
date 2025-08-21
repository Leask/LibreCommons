#!/bin/bash

function check_env_file() {
    if [ ! -f .env.production ]; then
        echo "Error: .env.production file not found!"
        exit 1
    fi
}

function build() {
    echo "Building and starting containers..."
    docker-compose up --build -d
}

function rebuild() {
    echo "Rebuilding containers (without cache)..."
    docker-compose build --no-cache
    docker-compose up -d
}

function restart() {
    echo "Restarting containers..."
    docker-compose down
    docker-compose up -d
}

function logs() {
    docker-compose logs -f
}

case "$1" in
    "build")
        check_env_file
        build
        ;;
    "rebuild")
        check_env_file
        rebuild
        ;;
    "restart")
        check_env_file
        restart
        ;;
    "logs")
        logs
        ;;
    *)
        echo "Usage: $0 {build|rebuild|restart|logs}"
        echo "  build   - Initial build and start"
        echo "  rebuild - Rebuild without cache"
        echo "  restart - Restart containers"
        echo "  logs    - View logs"
        exit 1
        ;;
esac

if [ $? -eq 0 ]; then
    echo "Operation completed successfully. You can access the application at http://localhost:3002"
    echo "To view logs, run: ./docker.sh logs"
else
    echo "Operation failed."
    exit 1
fi 