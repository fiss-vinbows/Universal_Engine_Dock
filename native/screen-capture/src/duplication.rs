//! DXGI Desktop Duplication で、1つのディスプレイの一部を取る。
//!
//! 新しい画面の絵が届いたら、GPU の中で desktop(手元の写し)へ写しておく。取る時は desktop から範囲だけを
//! staging(CPU から読めるテクスチャ)へ写して読む。画面が変わっていない時も desktop から読めるので、範囲が変わっても取れる。
//!
//! 1つのディスプレイの Desktop Duplication は、1つのプロセスに1つしか作れない。分け合いは呼ぶ側で行う。

use std::time::{Duration, Instant};

use windows::Win32::Foundation::{E_INVALIDARG, HMODULE, RECT};
use windows::Win32::Graphics::Direct3D::D3D_DRIVER_TYPE_UNKNOWN;
use windows::Win32::Graphics::Direct3D11::{
    D3D11_BOX, D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_FLAG, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE, D3D11_SDK_VERSION,
    D3D11_TEXTURE2D_DESC, D3D11_USAGE_DEFAULT, D3D11_USAGE_STAGING, D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext,
    ID3D11Texture2D,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_MODE_ROTATION_IDENTITY, DXGI_MODE_ROTATION_UNSPECIFIED, DXGI_SAMPLE_DESC,
};
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_NOT_FOUND, DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO, IDXGIAdapter1,
    IDXGIFactory1, IDXGIOutput1, IDXGIOutputDuplication, IDXGIResource,
};
use windows::core::{Error, Interface, Result};

use crate::pixels::copy_bgra;

/// 作った直後の1枚目は画面が変わらなくても届くが、少し待つことがある
const FIRST_FRAME_TIMEOUT: Duration = Duration::from_millis(500);

/// 範囲(仮想画面の物理ピクセル)
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Area {
    pub left: i32,
    pub top: i32,
    pub width: u32,
    pub height: u32,
}

impl Area {
    fn of(r: RECT) -> Self {
        Self { left: r.left, top: r.top, width: r.right.abs_diff(r.left), height: r.bottom.abs_diff(r.top) }
    }

    /// other をすべて含むか
    pub fn contains(&self, other: &Self) -> bool {
        let inside = |start: i32, size: u32, s: i32, n: u32| {
            start <= s && i64::from(s) + i64::from(n) <= i64::from(start) + i64::from(size)
        };
        other.width > 0
            && other.height > 0
            && inside(self.left, self.width, other.left, other.width)
            && inside(self.top, self.height, other.top, other.height)
    }
}

/// area を含むディスプレイを探す。縦置き(回転)のディスプレイは絵の向きが違うので使わない。
fn find_output(area: &Area) -> Result<(IDXGIAdapter1, IDXGIOutput1, Area)> {
    unsafe {
        let factory: IDXGIFactory1 = CreateDXGIFactory1()?;
        let mut adapters = 0..;
        while let Some(adapter) = found(factory.EnumAdapters1(adapters.next().unwrap_or(u32::MAX)))? {
            let mut outputs = 0..;
            while let Some(output) = found(adapter.EnumOutputs(outputs.next().unwrap_or(u32::MAX)))? {
                let desc = output.GetDesc()?;
                let upright = [DXGI_MODE_ROTATION_UNSPECIFIED, DXGI_MODE_ROTATION_IDENTITY].contains(&desc.Rotation);
                let screen = Area::of(desc.DesktopCoordinates);
                if desc.AttachedToDesktop.as_bool() && upright && screen.contains(area) {
                    return Ok((adapter, output.cast()?, screen));
                }
            }
        }
    }
    Err(DXGI_ERROR_NOT_FOUND.into())
}

/// 一覧の終わり(NOT_FOUND)を None にする
fn found<T>(item: Result<T>) -> Result<Option<T>> {
    match item {
        Ok(item) => Ok(Some(item)),
        Err(e) if e.code() == DXGI_ERROR_NOT_FOUND => Ok(None),
        Err(e) => Err(e),
    }
}

/// 動いている Desktop Duplication
struct Session {
    screen: Area,
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    duplication: IDXGIOutputDuplication,
    /// 画面の絵の写しと、その大きさ
    desktop: Option<(ID3D11Texture2D, Area)>,
    staging: Option<(ID3D11Texture2D, (u32, u32))>,
    /// 写した新しい画面の絵の数
    frames: u64,
}

impl Session {
    fn open(area: &Area) -> Result<Self> {
        let (adapter, output, screen) = find_output(area)?;
        let (mut device, mut context) = (None, None);
        unsafe {
            D3D11CreateDevice(
                &adapter, D3D_DRIVER_TYPE_UNKNOWN, HMODULE::default(), D3D11_CREATE_DEVICE_FLAG(0), None, D3D11_SDK_VERSION,
                Some(&mut device), None, Some(&mut context),
            )?;
        }
        let (device, context): (ID3D11Device, _) = (device.ok_or_else(Error::empty)?, context.ok_or_else(Error::empty)?);
        let duplication = unsafe { output.DuplicateOutput(&device)? };
        Ok(Self { screen, device, context, duplication, desktop: None, staging: None, frames: 0 })
    }

    fn texture(&self, desc: &D3D11_TEXTURE2D_DESC) -> Result<ID3D11Texture2D> {
        let mut texture = None;
        unsafe { self.device.CreateTexture2D(desc, None, Some(&mut texture))? };
        texture.ok_or_else(Error::empty)
    }

    /// 新しい画面の絵が届いていれば desktop へ写す。まだ1枚も写していない時は、届くまで少し待つ。
    fn update_desktop(&mut self) -> Result<()> {
        let deadline = Instant::now() + FIRST_FRAME_TIMEOUT;
        loop {
            let wait = if self.desktop.is_some() { Duration::ZERO } else { deadline.saturating_duration_since(Instant::now()) };
            let (mut info, mut resource) = (DXGI_OUTDUPL_FRAME_INFO::default(), None);
            match unsafe { self.duplication.AcquireNextFrame(wait.as_millis() as u32, &mut info, &mut resource) } {
                // 画面が変わっていない。手元の写しを使う
                Err(e) if e.code() == DXGI_ERROR_WAIT_TIMEOUT && self.desktop.is_some() => return Ok(()),
                other => other?,
            }
            // マウスの動きだけの知らせ(LastPresentTime が 0)は写さない。作った直後は、その絵がまだ黒い
            let copied = if info.LastPresentTime != 0 { self.copy_frame(resource) } else { Ok(()) };
            unsafe { self.duplication.ReleaseFrame()? };
            copied?;
            if self.desktop.is_some() {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(DXGI_ERROR_WAIT_TIMEOUT.into());
            }
        }
    }

    fn copy_frame(&mut self, resource: Option<IDXGIResource>) -> Result<()> {
        let frame: ID3D11Texture2D = resource.ok_or_else(Error::empty)?.cast()?;
        if self.desktop.is_none() {
            let mut desc = D3D11_TEXTURE2D_DESC::default();
            unsafe { frame.GetDesc(&mut desc) };
            if desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM {
                return Err(E_INVALIDARG.into()); // 1画素4バイトの BGRA 以外は読めない
            }
            let copy = self.texture(&D3D11_TEXTURE2D_DESC {
                MipLevels: 1, ArraySize: 1, Usage: D3D11_USAGE_DEFAULT, BindFlags: 0, CPUAccessFlags: 0, MiscFlags: 0, ..desc
            })?;
            self.desktop = Some((copy, Area { left: 0, top: 0, width: desc.Width, height: desc.Height }));
        }
        if let Some((desktop, _)) = &self.desktop {
            unsafe { self.context.CopyResource(desktop, &frame) };
            self.frames += 1;
        }
        Ok(())
    }

    fn staging_for(&mut self, width: u32, height: u32) -> Result<ID3D11Texture2D> {
        if let Some((staging, size)) = &self.staging
            && *size == (width, height)
        {
            return Ok(staging.clone());
        }
        let staging = self.texture(&D3D11_TEXTURE2D_DESC {
            Width: width, Height: height, MipLevels: 1, ArraySize: 1, Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_STAGING, BindFlags: 0, CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32, MiscFlags: 0,
        })?;
        self.staging = Some((staging.clone(), (width, height)));
        Ok(staging)
    }

    fn grab(&mut self, area: &Area, rgb: bool, target: &mut [u8]) -> Result<()> {
        self.update_desktop()?;
        let staging = self.staging_for(area.width, area.height)?;
        let inner = Area { left: area.left - self.screen.left, top: area.top - self.screen.top, ..*area };
        // はみ出した範囲を GPU に写させると、何が起きるか決まっていない。
        // 大きさが違うのは、画面の拡大率に対応していないプロセスで、縮めた座標を渡された時。そのまま撮ると位置がずれる
        let fits = |size: &Area| (size.width, size.height) == (self.screen.width, self.screen.height) && size.contains(&inner);
        let Some((desktop, _)) = self.desktop.as_ref().filter(|(_, size)| fits(size)) else {
            return Err(E_INVALIDARG.into());
        };
        let (left, top) = (inner.left as u32, inner.top as u32);
        let part = D3D11_BOX { left, top, front: 0, right: left + area.width, bottom: top + area.height, back: 1 };
        unsafe {
            self.context.CopySubresourceRegion(&staging, 0, 0, 0, 0, desktop, 0, Some(&part));
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            self.context.Map(&staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))?;
            let (pitch, width) = (mapped.RowPitch as usize, area.width as usize);
            // 最後の行の後ろの余りは読めるとは限らないので、含めない
            let size = pitch * (area.height as usize - 1) + width * 4;
            copy_bgra(std::slice::from_raw_parts(mapped.pData.cast(), size), pitch, width, target, rgb);
            self.context.Unmap(&staging, 0);
        }
        Ok(())
    }
}

/// 1つのディスプレイを取る物。取れなくなった時は、次に取る時に作り直す。
pub struct Grabber {
    session: Option<Session>,
    frames: u64,
}

impl Grabber {
    /// area を含むディスプレイを使い始める
    pub fn open(area: &Area) -> Result<Self> {
        Ok(Self { session: Some(Session::open(area)?), frames: 0 })
    }

    /// 届いた新しい画面の絵の数。前に撮った時から増えていれば、画面が変わっている
    pub fn frames(&self) -> u64 {
        self.frames
    }

    /// 新しい絵が届いていれば受け取る(待たない)。撮るより軽いので、画面が変わるのを待つ時に繰り返し呼べる。
    /// 取れなくなっていた時は失敗を返し、作り直しは次の grab に任せる。
    pub fn update(&mut self) -> Result<()> {
        let mut session = self.session.take().ok_or(DXGI_ERROR_ACCESS_LOST)?;
        session.update_desktop()?;
        self.keep(session);
        Ok(())
    }

    /// 使い終えた session を戻し、届いた絵の数を足す
    fn keep(&mut self, mut session: Session) {
        self.frames += std::mem::take(&mut session.frames);
        self.session = Some(session);
    }

    /// area を target(幅×高さ×3 バイト)へ書く。
    pub fn grab(&mut self, area: &Area, rgb: bool, target: &mut [u8]) -> Result<()> {
        let first = self.try_grab(area, rgb, target);
        match first {
            // 画面の大きさが変わった・UAC の画面になった等。すぐに作り直せることが多い
            Err(e) if e.code() == DXGI_ERROR_ACCESS_LOST => self.try_grab(area, rgb, target),
            other => other,
        }
    }

    fn try_grab(&mut self, area: &Area, rgb: bool, target: &mut [u8]) -> Result<()> {
        if target.len() != area.width as usize * area.height as usize * 3 || target.is_empty() {
            return Err(E_INVALIDARG.into());
        }
        let mut session = match self.session.take() {
            Some(session) => session,
            None => Session::open(area)?,
        };
        session.grab(area, rgb, target)?; // 失敗した物は捨てる
        self.keep(session);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn area(left: i32, top: i32, width: u32, height: u32) -> Area {
        Area { left, top, width, height }
    }

    #[test]
    fn contains_only_areas_inside_one_screen() {
        let screen = area(-1920, 0, 1920, 1080); // 左に置いたディスプレイ
        assert!(screen.contains(&area(-1920, 0, 1920, 1080)));
        assert!(!screen.contains(&area(-10, 0, 20, 10)), "2つのディスプレイにまたがる");
        assert!(!screen.contains(&area(-1920, 1000, 10, 81)), "下にはみ出す");
        assert!(!screen.contains(&area(-1920, 0, 0, 10)), "大きさが無い");
        assert!(!screen.contains(&area(i32::MAX, 0, u32::MAX, 10)), "あふれる値");
    }
}
