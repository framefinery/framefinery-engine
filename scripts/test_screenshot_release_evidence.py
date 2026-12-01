"""Test exact effective screenshot manifest and input identities."""

from pathlib import Path
import tempfile
import unittest

import screenshot_release_evidence as screenshots
import review_release_campaign as review


class ScreenshotRosterTest(unittest.TestCase):
    def test_overlay_relative_crop_source_fingerprint_and_change(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root=Path(directory).resolve()
            local=root/"local"
            local.mkdir()
            asset=root/"crop-source.yuv"
            asset.write_bytes(bytes(range(24)))
            manifest=local/"screenshot-sweep-444.csv"
            manifest.write_text(
                "# source=id=shot,path=crop-source.yuv,width=4,height=4,format=yuv420p8\n"
                "name,width,height,frames,format,pattern,fps,source,crop_x,crop_y\n"
                "crop,2,2,1,yuv420p8,source_crop,30,shot,0,0\n"
            )
            (root/manifest.name).write_text(
                "name,width,height,frames,format,pattern,fps\nwrong,4,4,1,yuv420p8,black,30\n")
            local.chmod(0o700)
            for path in (asset,manifest,root/manifest.name):
                path.chmod(0o600)
            name=manifest.stem
            entry=dict(manifest={"path":"local/"+manifest.name,**screenshots.fingerprint(manifest)},
                       sources={asset.name:{"path":str(asset),**screenshots.fingerprint(asset)}})
            roster={"version":1,"sets":{name:entry}}
            self.assertEqual(screenshots.verify(roster,root,(name,),root,review.protected),{name:entry})
            asset.chmod(0o620)
            with self.assertRaisesRegex(ValueError,"writable outside the protected account"):
                screenshots.verify(roster,root,(name,),root,review.protected)
            asset.chmod(0o600)
            asset.write_bytes(bytes(reversed(range(24))))
            with self.assertRaisesRegex(ValueError,"screenshot source bytes differ"):
                screenshots.verify(roster,root,(name,),root,review.protected)
