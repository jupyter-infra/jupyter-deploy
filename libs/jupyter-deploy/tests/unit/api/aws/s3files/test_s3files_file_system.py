import unittest
from unittest.mock import Mock

from botocore.exceptions import ClientError

from jupyter_deploy.api.aws.s3files.s3files_file_system import describe_file_systems_allow_missing


def _client() -> Mock:
    client = Mock()
    client.exceptions.ResourceNotFoundException = type("ResourceNotFoundException", (Exception,), {})
    return client


class TestDescribeFileSystems(unittest.TestCase):
    def test_describes_each_file_system(self) -> None:
        client = _client()
        client.get_file_system.side_effect = [
            {"fileSystemId": "fs-1", "status": "available"},
            {"fileSystemId": "fs-2", "status": "creating"},
        ]

        result = describe_file_systems_allow_missing(client, file_system_ids=["fs-1", "fs-2"])

        self.assertEqual(
            [(fs["fileSystemId"], fs["status"]) for fs in result], [("fs-1", "available"), ("fs-2", "creating")]
        )
        self.assertEqual(
            [c.kwargs for c in client.get_file_system.call_args_list],
            [{"fileSystemId": "fs-1"}, {"fileSystemId": "fs-2"}],
        )

    def test_skips_a_file_system_that_no_longer_exists(self) -> None:
        client = _client()
        client.get_file_system.side_effect = [
            client.exceptions.ResourceNotFoundException(),
            {"fileSystemId": "fs-2", "status": "available"},
        ]

        result = describe_file_systems_allow_missing(client, file_system_ids=["fs-gone", "fs-2", ""])

        self.assertEqual([fs["fileSystemId"] for fs in result], ["fs-2"])
        self.assertEqual(
            [c.kwargs["fileSystemId"] for c in client.get_file_system.call_args_list],
            ["fs-gone", "fs-2"],
        )

    def test_other_errors_raise(self) -> None:
        client = _client()
        client.get_file_system.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "GetFileSystem"
        )

        with self.assertRaises(ClientError):
            describe_file_systems_allow_missing(client, file_system_ids=["fs-1"])
