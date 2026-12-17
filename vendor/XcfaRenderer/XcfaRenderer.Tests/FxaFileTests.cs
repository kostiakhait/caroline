using MessagePack;
using XcfaRenderer;

namespace XcfaRenderer.Tests;

/// <summary>
/// A tiny synthetic .fxa laid out as FaceAnimation/Fxa.py writes it: two stored
/// frames, a segment that uses them as 1, 0, 1, and a mask for the first only.
/// </summary>
public sealed class FxaFileTests : IDisposable
{
    private readonly string _path = Path.Combine(Path.GetTempPath(), $"fxa_test_{Guid.NewGuid():N}.fxa");

    private static readonly byte[] Base = { 0xFF, 0xD8, 1 };
    private static readonly byte[] Frame0 = { 0xFF, 0xD8, 10, 11 };
    private static readonly byte[] Frame1 = { 0xFF, 0xD8, 20, 21, 22 };
    private static readonly byte[] BaseMask = { 7, 7 };
    private static readonly byte[] Mask0 = { 8, 8, 8 };
    private static readonly float[] Features = Enumerable.Range(0, 48).Select(i => (float)i).ToArray();

    public FxaFileTests()
    {
        using var file = new MemoryStream();
        file.Write("FXA1"u8);
        file.Write(BitConverter.GetBytes((uint)2));
        file.Write(BitConverter.GetBytes((ulong)0)); // patched below
        string Blob(byte[] data)
        {
            var offset = file.Position;
            file.Write(data);
            return $"[{offset}, {data.Length}]";
        }
        static string Floats(float[] v)
        {
            var bytes = new byte[v.Length * 4];
            Buffer.BlockCopy(v, 0, bytes, 0, bytes.Length);
            return Convert.ToBase64String(bytes);
        }
        var basis = Blob(Base);
        var frame0 = Blob(Frame0);
        var frame1 = Blob(Frame1);
        var baseMask = Blob(BaseMask);
        var mask0 = Blob(Mask0);
        var json = $$"""
        {
          "v": 2, "cfa_v": 4, "fps": 25, "full": [16, 24], "crop": [2, 4, 8, 10], "n_frames": 2,
          "face_region": {"x_frac": 0.125, "y_frac": 0.2, "w_frac": 0.5, "h_frac": 0.4},
          "base": {{basis}}, "frames": [{{frame0}}, {{frame1}}],
          "base_bg": {{baseMask}}, "bg": [{{mask0}}, [0, 0]],
          "segments": [
            {"id": 0, "frames": [1, 0, 1], "blink": true, "mf": "{{Floats(Features[..16])}}",
             "af": "{{Floats(Features)}}", "sil_mul": 0.2}
          ]
        }
        """;
        var catalog = MessagePackSerializer.ConvertFromJson(json);
        var catalogOffset = file.Position;
        file.Write(catalog);
        file.Write(BitConverter.GetBytes((ulong)catalog.Length));
        var bytes = file.ToArray();
        BitConverter.GetBytes((ulong)catalogOffset).CopyTo(bytes, 8);
        File.WriteAllBytes(_path, bytes);
    }

    public void Dispose() => File.Delete(_path);

    [Fact]
    public void SegmentsPointAtTheStoredFrames()
    {
        using var model = XcfaFile.Open(_path);
        var catalog = model.Catalog;
        Assert.Equal(25f, catalog.Fps);
        var seg = Assert.Single(catalog.Segments);
        Assert.Equal(3, seg.FrameCount);
        Assert.Equal((24, 16), (seg.Height, seg.Width));
        Assert.Empty(seg.Flows);
        Assert.True(seg.Blink);
        Assert.True(seg.IsSilence);
        Assert.Equal(0.2f, seg.SilenceMul);
        Assert.Equal(Features[..16], seg.MeanFeatures);
        Assert.Equal(Features[32..], seg.AudioFeatures[2]);
        Assert.Equal(Base, model.ReadBaseImage());
        Assert.Equal(Frame1, model.ReadFrame(seg, 0));
        Assert.Equal(Frame0, model.ReadFrame(seg, 1));
        Assert.Equal(Frame1, model.ReadFrame(seg, 2));
    }

    [Fact]
    public void MasksBelongToTheStoredFrames()
    {
        using var model = XcfaFile.Open(_path);
        var seg = model.Catalog.Segments[0];
        Assert.True(model.Catalog.HasBg);
        Assert.Equal(new MaskBox(16, 24, 2, 4, 8, 10), model.Catalog.MaskBox);
        Assert.Equal(BaseMask, model.ReadBaseBgMask());
        Assert.Equal(Mask0, model.ReadFrameBgMask(seg, 1));
        Assert.Equal(0, seg.BgFrames![0].Size);
        Assert.Null(AlphaCompositor.LoadFrameMask(model, seg, 0, 16, 24));
    }

    [Fact]
    public void AnUnknownVersionIsRefused()
    {
        var bytes = File.ReadAllBytes(_path);
        bytes[4] = 9;
        File.WriteAllBytes(_path, bytes);
        Assert.Throws<NotSupportedException>(() => XcfaFile.Open(_path));
    }
}
