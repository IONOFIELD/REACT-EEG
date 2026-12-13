# fly-assets (WP3)

Builds the C3 cache and the `roi_synapses.parquet` table WP2 reads. Nothing here calls neuPrint or GCS unless you run `build` or `serve --fetch`.

The neuPrint token is found the same way FLYCNS finds it, so storing it once is enough: `NEUPRINT_TOKEN`, then `NEUPRINT_APPLICATION_CREDENTIALS`, then the OS keychain (`keyring` service `neuprint.janelia.org`, username `token`, where FLYCNS `setup.cmd` saves it), then the older `~/.neuprint_token` file FLYCNS setup used to write. Read only: this package never writes the token anywhere. `python -m fly_assets token-status` says where it was found, never its value.

```
pip install -r requirements.txt
python -m fly_assets token-status
python -m fly_assets build --cache services/fly-assets/cache
python -m fly_assets check --cache services/fly-assets/cache
python -m fly_assets serve --cache services/fly-assets/cache
```

`cache/` is gitignored. The parquet is connectome-derived and is not committed.

| File | Role |
|---|---|
| `roi_synapses.parquet` | `bodyId int64, roi str, pre int32, post int32`. One row per neuron per primary ROI (`Client.primary_rois`) with `pre + post > 0`, from neuPrint `roiInfo`. |
| `MANIFEST.json` | FLYCNS `rowhash-v2` for that parquet (row digest, column sums, file sha256) plus the somata file hash. |
| `c3-manifest.json` | `GET /v1/assets/manifest`. `assetsManifestDigest` is the sha256 of `MANIFEST.json`. |
| `somata.bin` | `xyz float32[N×3]`, pad to 8 bytes, `bodyId uint64[N]`, `superclassIdx uint8[N]` (255 unknown). Sorted by bodyId. Neurons with no finite soma are omitted. |

Scene frame: `scene_um = axes(voxel * 0.008) - offset` with `axes` `+x-z+y` and `offset` the bounding-box centre of the somata, in scene micrometres. Synapse `xyz` is the presynaptic site. SWC uses the same frame.

GCS neuropil meshes are not part of `build`. `fly_assets.meshes` can decimate a mask and write a glB; a `rois/<name>.glb` plus a sidecar `{"name", "primary"}` is picked up the next time the C3 manifest is written.

Tests (no network, no committed fixtures):

```
python -m pytest services/fly-assets/tests -q
```
