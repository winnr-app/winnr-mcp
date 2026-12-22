"""Google sign-in for the hosted server: a Firebase Admin credential from FIREBASE_SERVICE_ACCOUNT.

`"type": "service_account"` is a private key. `"type": "external_account"` is not a secret: the AWS role
the server runs as is exchanged with Google for a one-hour token (workload identity federation).
"""

from __future__ import annotations

from typing import Any

SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/datastore",
    "https://www.googleapis.com/auth/firebase",
    "https://www.googleapis.com/auth/identitytoolkit",
]


def credential(info: dict[str, Any]):
    from firebase_admin import credentials

    if info.get("type") != "external_account":
        return credentials.Certificate(info)

    import boto3
    from google.auth import aws

    session = boto3.Session()

    class AwsIdentity(aws.AwsSecurityCredentialsSupplier):
        def get_aws_security_credentials(self, context, request):
            c = session.get_credentials().get_frozen_credentials()
            return aws.AwsSecurityCredentials(c.access_key, c.secret_key, c.token)

        def get_aws_region(self, context, request):
            return session.region_name or "us-east-1"

    class Keyless(credentials.Base):
        project_id = info["project_id"]

        def __init__(self) -> None:
            self._google = aws.Credentials(
                audience=info["audience"],
                subject_token_type=info["subject_token_type"],
                token_url=info["token_url"],
                service_account_impersonation_url=info["service_account_impersonation_url"],
                aws_security_credentials_supplier=AwsIdentity(),
                scopes=SCOPES,
            )

        def get_credential(self):
            return self._google

    return Keyless()
