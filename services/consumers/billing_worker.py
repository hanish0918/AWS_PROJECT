from services.consumers.base_worker import main


def handle(event):
    return "INVOICE:" + event.data["orderId"]


if __name__ == "__main__":
    main(handle)
