from services.consumers.base_worker import main


def handle(event):
    data = event.data
    amount = (
        data["money"]["amount"]
        if event.meta.get("schemaVersion", "").startswith("2.")
        else data["amount"]
    )
    return "REVIEW" if amount >= 1000 else "CLEAR"


if __name__ == "__main__":
    main(handle)
