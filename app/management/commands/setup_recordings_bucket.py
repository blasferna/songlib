"""
Create and configure the private S3 bucket used for recordings.

Idempotent: safe to run on every deploy. It

- creates the bucket if it does not exist,
- blocks all public access (files are only reachable through presigned URLs),
- enables default server-side encryption (SSE-S3),
- sets CORS so browsers can upload directly with presigned POSTs,
- aborts incomplete multipart uploads after one day.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create/configure the private S3 bucket for recordings."

    def add_arguments(self, parser):
        parser.add_argument(
            "--bucket",
            default=getattr(settings, "AWS_STORAGE_BUCKET_NAME", ""),
            help="Bucket name (defaults to AWS_STORAGE_BUCKET_NAME).",
        )
        parser.add_argument(
            "--region",
            default=getattr(settings, "AWS_S3_REGION_NAME", None) or "us-east-1",
            help="AWS region (defaults to AWS_S3_REGION_NAME or us-east-1).",
        )

    def handle(self, *args, bucket, region, **options):
        import boto3
        from botocore.exceptions import ClientError

        if not bucket:
            raise CommandError("Set AWS_STORAGE_BUCKET_NAME or pass --bucket.")

        client = boto3.client(
            "s3",
            region_name=region,
            aws_access_key_id=getattr(settings, "AWS_ACCESS_KEY_ID", None),
            aws_secret_access_key=getattr(settings, "AWS_SECRET_ACCESS_KEY", None),
            endpoint_url=getattr(settings, "AWS_S3_ENDPOINT_URL", None),
        )

        def step(label, fn, **kwargs):
            try:
                fn(**kwargs)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                raise CommandError(f"{label} failed ({code}): {exc}") from exc
            self.stdout.write(self.style.SUCCESS(f"✓ {label}"))

        try:
            client.head_bucket(Bucket=bucket)
            self.stdout.write(f"Bucket {bucket} already exists.")
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("403", "Forbidden", "AccessDenied"):
                raise CommandError(
                    f"Bucket {bucket} exists but these credentials cannot access it "
                    "(it may belong to another account)."
                ) from exc
            if code not in ("404", "NoSuchBucket", "NotFound"):
                raise CommandError(f"Could not check bucket ({code}): {exc}") from exc
            kwargs = {"Bucket": bucket}
            if region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
            step(f"Create bucket {bucket} in {region}", client.create_bucket, **kwargs)

        step(
            "Block all public access",
            client.put_public_access_block,
            Bucket=bucket,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        step(
            "Default encryption (SSE-S3)",
            client.put_bucket_encryption,
            Bucket=bucket,
            ServerSideEncryptionConfiguration={
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            },
        )
        origins = list(settings.RECORDINGS_CORS_ORIGINS)
        step(
            f"CORS for {', '.join(origins)}",
            client.put_bucket_cors,
            Bucket=bucket,
            CORSConfiguration={
                "CORSRules": [
                    {
                        "AllowedOrigins": origins,
                        "AllowedMethods": ["GET", "HEAD", "POST", "PUT"],
                        "AllowedHeaders": ["*"],
                        "ExposeHeaders": [
                            "ETag",
                            "Content-Length",
                            "Content-Range",
                            "Accept-Ranges",
                        ],
                        "MaxAgeSeconds": 3600,
                    }
                ]
            },
        )
        step(
            "Abort incomplete multipart uploads after 1 day",
            client.put_bucket_lifecycle_configuration,
            Bucket=bucket,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "abort-incomplete-multipart",
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
                    }
                ]
            },
        )
        self.stdout.write(self.style.SUCCESS(f"Bucket {bucket} is ready."))
