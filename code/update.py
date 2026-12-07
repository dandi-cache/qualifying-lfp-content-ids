"""Which NWB files hold an acquisition ElectricalSeries fast enough to be worth spike sorting.

A file qualifies when at least one ElectricalSeries in its acquisition submodule samples above
10 kHz. Lower-rate series, LFP among them, are what this threshold exists to exclude.

Only files `content-id-to-valid-nwb-file` has already confirmed open are streamed, so nothing here
spends a round trip on an asset known to fail.

Everything shared -- the argument parsing, the logging, the batch cap, the stage-routed and
size-capped error logs, the incremental frontier, the output paths and testing mode -- comes from
`dandi_cache_utils`, which the runtime image carries.
"""

import _local_utils
import dandi_cache_utils as dandi_cache

#: The side output: which content IDs failed to be assessed, rather than failing to qualify.
#: They are excluded from later runs, since a failure here repeats rather than resolves.
ERROR_IDS = "error_ids.jsonl"

# Streaming through SpikeInterface has a log of its own, so a week of its failures is triageable
# apart from anything unexpected.
STAGES = {
    "reading the ElectricalSeries rates": "spikeinterface_errors.txt",
}


def content_url(*, content_id: str, path: str) -> str:
    """The public URL of the content a content ID names, for a streaming reader.

    Not looked up by path through the DANDI API. The API finds a path in the Dandiset's most recent
    published version, while upstream lists a path from whichever version holds it, often only the
    draft, so an asset added since the last publication was not found. A path can also hold other
    content in another version. The content ID names exactly the bytes this cache answers for.

    The path only says whether the content is an HDF5 blob or a Zarr store.
    """
    if dandi_cache.nwb.is_zarr_path(path):
        url = dandi_cache.s3.zarr_url(content_id)
    else:
        url = dandi_cache.s3.blob_url(content_id)
    return url


def file_qualifies(url: str, /) -> bool:
    """Whether any acquisition ElectricalSeries in the file samples above the rate threshold."""
    return any(
        _local_utils.is_above_rate_threshold(recording) for recording in _local_utils.get_acquisition_recordings(url)
    )


def main() -> None:
    dataset, arguments = dandi_cache.open_dataset()
    validity = dataset.read_input("content-id-to-valid-nwb-file")
    locations = dataset.read_input("content-id-to-nwb-file")

    assessed = dataset.read_output_lookup()
    error_ids = dataset.read_output_ids(ERROR_IDS)

    # A content ID whose assessment has already failed is left out rather than retried: the
    # failures here are properties of the file, so a retry spends the same stream to fail again.
    candidates = [
        content_id for content_id in locations if content_id not in error_ids and validity.get(content_id) is True
    ]

    def assess(content_id, item) -> bool:
        dandiset_id, path = dandi_cache.api.split_location(locations[content_id])
        # Reported with any failure, so an error log names the asset rather than only its content ID.
        item.context.update({"dandiset ID": dandiset_id, "path": path})

        url = content_url(content_id=content_id, path=path)
        item.context["URL"] = url

        item.stage = "reading the ElectricalSeries rates"
        return file_qualifies(url)

    dandi_cache.run_incremental_update(
        dataset,
        candidates=candidates,
        process=assess,
        recorded=assessed,
        limit=dataset.limit(arguments.limit),
        # A failed assessment is not recorded as a `false`: this cache's `false` means the file
        # does not qualify, and conflating the two would publish a judgement never made.
        # `error_ids` is what keeps the item out of later runs instead.
        on_failure=dandi_cache.SKIP,
        on_error=lambda content_id, _item: error_ids.add(content_id),
        on_write=lambda: dataset.write_output_ids(error_ids, ERROR_IDS),
        stages=STAGES,
        describe=lambda qualifies: "qualifies" if qualifies else "does not qualify",
        checkpoint_every=50,
    )


if __name__ == "__main__":
    main()
