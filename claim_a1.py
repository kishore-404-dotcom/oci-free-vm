import os
import smtplib
import sys
import time
from email.message import EmailMessage

import oci


def env_required(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        print(f"ERROR: Missing required environment variable: {name}", file=sys.stderr)
        sys.exit(1)
    return val


def write_github_output(values: dict[str, str]) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not gh_out:
        return
    with open(gh_out, "a", encoding="utf-8") as fh:
        for key, val in values.items():
            safe_val = str(val).replace("\r", " ").replace("\n", " ")
            fh.write(f"{key}={safe_val}\n")


def send_ons_notification(config: dict, subject: str, body: str) -> None:
    topic_id = os.environ.get("OCI_ONS_TOPIC_ID", "").strip()
    ons_endpoint = os.environ.get("OCI_ONS_ENDPOINT", "").strip()
    if not (topic_id and ons_endpoint):
        return

    try:
        ons_client = oci.ons.NotificationDataPlaneClient(
            config, service_endpoint=ons_endpoint
        )
        ons_client.publish_message(
            topic_id=topic_id,
            message_details=oci.ons.models.MessageDetails(title=subject, body=body),
        )
        print("OCI Notification published successfully.")
    except Exception as exc:
        print(f"WARNING: Failed to publish OCI notification: {exc}", file=sys.stderr)


def send_email_notification(subject: str, body: str) -> None:
    smtp_user = os.environ.get("SMTP_EMAIL", "").strip()
    smtp_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip()
    notify_to = os.environ.get("NOTIFY_EMAIL", smtp_user).strip()
    if not (smtp_user and smtp_pass and notify_to):
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = notify_to
    msg.set_content(body)

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        print("SMTP notification email sent successfully.")
    except Exception as exc:
        print(f"WARNING: Failed to send SMTP email notification: {exc}", file=sys.stderr)


def find_existing_a1(compute_client: oci.core.ComputeClient, compartment_id: str):
    instances = oci.pagination.list_call_get_all_results(
        compute_client.list_instances, compartment_id=compartment_id
    ).data
    for inst in instances:
        if inst.shape == "VM.Standard.A1.Flex" and inst.lifecycle_state not in (
            "TERMINATED",
            "TERMINATING",
        ):
            return inst
    return None


def get_public_ip(
    compute_client: oci.core.ComputeClient,
    network_client: oci.core.VirtualNetworkClient,
    compartment_id: str,
    instance_id: str,
) -> str:
    for _ in range(6):
        attachments = compute_client.list_vnic_attachments(
            compartment_id=compartment_id, instance_id=instance_id
        ).data
        for att in attachments:
            if att.vnic_id:
                vnic = network_client.get_vnic(att.vnic_id).data
                if vnic.public_ip:
                    return vnic.public_ip
        time.sleep(10)
    return "(pending - check OCI Console)"


def main() -> int:
    user_ocid = env_required("OCI_USER_OCID")
    tenancy_ocid = env_required("OCI_TENANCY_OCID")
    fingerprint = env_required("OCI_FINGERPRINT")
    private_key_content = env_required("OCI_PRIVATE_KEY")
    region = os.environ.get("OCI_REGION", "us-phoenix-1").strip() or "us-phoenix-1"

    compartment_id = os.environ.get("OCI_COMPARTMENT_ID", tenancy_ocid).strip() or tenancy_ocid
    subnet_id = env_required("OCI_SUBNET_ID")
    image_id = env_required("OCI_IMAGE_ID")
    ssh_public_key = env_required("OCI_SSH_PUBLIC_KEY")

    display_name = os.environ.get("OCI_DISPLAY_NAME", "always-free-a1").strip()
    ocpus = float(os.environ.get("OCI_OCPUS", "2"))
    memory_in_gbs = float(os.environ.get("OCI_MEMORY_GB", "12"))
    boot_volume_size_gb = int(os.environ.get("OCI_BOOT_VOLUME_GB", "100"))
    ads_raw = env_required("OCI_AVAILABILITY_DOMAINS")
    availability_domains = [ad.strip() for ad in ads_raw.split(",") if ad.strip()]

    loop_duration_secs = int(os.environ.get("LOOP_DURATION_SECONDS", "240"))
    retry_delay_secs = int(os.environ.get("RETRY_DELAY_SECONDS", "45"))
    rate_limit_backoff_secs = int(os.environ.get("RATE_LIMIT_BACKOFF_SECONDS", "90"))

    config = {
        "user": user_ocid,
        "key_content": private_key_content,
        "fingerprint": fingerprint,
        "tenancy": tenancy_ocid,
        "region": region,
    }
    oci.config.validate_config(config)

    compute_client = oci.core.ComputeClient(
        config, retry_strategy=oci.retry.NoneRetryStrategy()
    )
    network_client = oci.core.VirtualNetworkClient(config)

    existing = find_existing_a1(compute_client, compartment_id)
    if existing is not None:
        print(
            f"Already provisioned: {existing.display_name} "
            f"(state={existing.lifecycle_state}). Stopping."
        )
        write_github_output({"created": "false", "already_exists": "true"})
        return 0

    print(
        f"Starting claim loop for VM.Standard.A1.Flex "
        f"({ocpus:g} OCPU, {memory_in_gbs:g} GB RAM, {boot_volume_size_gb} GB boot volume) "
        f"for up to {loop_duration_secs}s (interval {retry_delay_secs}s)..."
    )

    start_time = time.monotonic()
    attempt = 0
    ad_index = 0

    while True:
        attempt += 1
        ad = availability_domains[ad_index]
        ad_index = (ad_index + 1) % len(availability_domains)
        ad_label = f"AD-{((attempt - 1) % len(availability_domains)) + 1}"

        print(f"Attempt #{attempt} ({ad_label})...")
        launch_details = oci.core.models.LaunchInstanceDetails(
            availability_domain=ad,
            compartment_id=compartment_id,
            display_name=display_name,
            shape="VM.Standard.A1.Flex",
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                ocpus=ocpus,
                memory_in_gbs=memory_in_gbs,
            ),
            source_details=oci.core.models.InstanceSourceViaImageDetails(
                source_type="image",
                image_id=image_id,
                boot_volume_size_in_gbs=boot_volume_size_gb,
            ),
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=subnet_id,
                assign_public_ip=True,
            ),
            metadata={"ssh_authorized_keys": ssh_public_key},
        )

        sleep_for = retry_delay_secs
        try:
            resp = compute_client.launch_instance(launch_details)
            inst = resp.data
            print(f"SUCCESS! Provisioned {inst.display_name} in {ad_label}.")
            pub_ip = get_public_ip(compute_client, network_client, compartment_id, inst.id)

            subject = f"[OCI] Always Free A1 VM Created ({ad_label})!"
            body = (
                f"Your Oracle Cloud Always Free ARM VM is provisioned!\n\n"
                f"Name: {inst.display_name}\n"
                f"OCID: {inst.id}\n"
                f"Availability Domain: {ad}\n"
                f"Specs: {ocpus:g} OCPU, {memory_in_gbs:g} GB RAM, {boot_volume_size_gb} GB Boot Volume\n"
                f"Public IP: {pub_ip}\n"
                f"SSH: ssh ubuntu@{pub_ip}\n"
            )
            send_ons_notification(config, subject, body)
            send_email_notification(subject, body)
            write_github_output(
                {
                    "created": "true",
                    "already_exists": "false",
                    "display_name": inst.display_name,
                    "availability_domain": ad_label,
                }
            )
            return 0
        except oci.exceptions.ServiceError as err:
            msg = err.message or str(err)
            if err.status == 500 or "Out of host capacity" in msg:
                print(f"Out of host capacity ({ad_label}).")
            elif err.status == 429 or "TooManyRequests" in msg:
                print(f"Rate limited (429) on {ad_label}. Backing off {rate_limit_backoff_secs}s.")
                sleep_for = rate_limit_backoff_secs
            else:
                print(
                    f"ERROR on {ad_label} (HTTP {err.status}, code={err.code}): {msg}",
                    file=sys.stderr,
                )
                if err.status in (400, 401, 403, 404) or err.code in (
                    "LimitExceeded",
                    "NotAuthorizedOrNotFound",
                ):
                    return 1

        elapsed = time.monotonic() - start_time
        if elapsed + sleep_for >= loop_duration_secs:
            print(f"Completed {attempt} attempts in {elapsed:.0f}s. Next scheduled run will continue.")
            write_github_output({"created": "false", "already_exists": "false"})
            return 0

        time.sleep(sleep_for)


if __name__ == "__main__":
    sys.exit(main())
