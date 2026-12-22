"""Return dead letters to their own queue."""

import click

from shared import aws_clients
from shared.config import require_env
from shared.unwrap_event import event_json


def queue_arn(sqs, url):
    return sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]


@click.command()
@click.option(
    "--queue",
    required=True,
    type=click.Choice(["intake", "fraud", "billing", "audit", "analytics"]),
)
@click.option("--status", is_flag=True)
@click.option("--cancel", is_flag=True)
def cli(queue, status, cancel):
    if status and cancel:
        raise click.UsageError("Choose either --status or --cancel")
    dlq, destination = require_env(
        queue.upper() + "_DLQ_URL", queue.upper() + "_QUEUE_URL"
    )
    sqs = aws_clients.client("sqs")
    source = queue_arn(sqs, dlq)
    if status or cancel:
        tasks = sqs.list_message_move_tasks(SourceArn=source).get("Results", [])
        if status:
            click.echo(event_json(tasks))
            return
        for task in tasks:
            if task["Status"] == "RUNNING":
                sqs.cancel_message_move_task(TaskHandle=task["TaskHandle"])
                click.echo("Cancellation requested")
                return
        raise click.ClickException("No running redrive")
    result = sqs.start_message_move_task(
        SourceArn=source, DestinationArn=queue_arn(sqs, destination)
    )
    click.echo(result["TaskHandle"])


if __name__ == "__main__":
    cli()
