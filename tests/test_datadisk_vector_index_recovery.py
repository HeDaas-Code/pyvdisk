import json

from pyvdisk import DataDisk, VFS


def test_datadisk_mount_rebuilds_a_missing_vector_index(tmp_path):
    image = tmp_path / "index-recovery.vdisk"
    DataDisk.create(str(image), 32 * 1024 * 1024)
    with DataDisk(str(image)) as disk:
        disk.vector.create_collection("memory", 3)
        disk.vector.upsert("memory", "one", [1, 0, 0], {"kind": "synthetic"})

    with VFS(str(image)) as vfs:
        for dirname in vfs.listdir("/.vectors"):
            config_path = "/.vectors/{0}/config.json".format(dirname)
            if not vfs.exists(config_path):
                continue
            config = json.loads(vfs.read_file(config_path).decode("utf-8"))
            if config.get("name") == "memory":
                vfs.remove("/.vectors/{0}/index.hnsw".format(dirname))
                break

    with DataDisk(str(image)) as recovered:
        assert recovered.vector.search("memory", [1, 0, 0])[0]["id"] == "one"
        config = recovered.vector.list_collections()[0]
        assert config["index_generation"] == config["generation"]
