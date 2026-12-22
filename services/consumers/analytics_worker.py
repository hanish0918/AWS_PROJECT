from services.consumers.base_worker import main


def handle(event):
    return "COUNTED"


if __name__ == "__main__":
    main(handle)
