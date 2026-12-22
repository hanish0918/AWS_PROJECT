from services.consumers.base_worker import main


def handle(event):
    return "AUDITED"


if __name__ == "__main__":
    main(handle)
