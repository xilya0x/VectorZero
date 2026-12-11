# RPM spec for VectorZero. Repackages the PyInstaller output (dist/VectorZero/); nothing is compiled here.
# Invoked by packaging/linux/build_rpm.sh, which defines: app_version, app_release, src_root.
%global debug_package %{nil}
%global _build_id_links none
# never strip / rewrite the frozen Python bundle
%global __os_install_post %{nil}
%global __arch_install_post %{nil}
%define _binary_payload w7.zstdio
AutoReqProv: no

Name:       vectorzero
Version:    %{app_version}
Release:    %{app_release}
Summary:    Offline-first desktop geospatial object detection
License:    GPL-3.0-or-later
URL:        https://github.com/xilya0x/VectorZero
BuildArch:  x86_64
Requires:   mesa-libGL, mesa-libEGL, libglvnd-opengl, libxkbcommon, libxkbcommon-x11, dbus-libs, glib2, fontconfig, xcb-util-cursor, xcb-util-image, xcb-util-keysyms, xcb-util-renderutil, xcb-util-wm

%description
VectorZero (V0-GIS) runs local ONNX object detection on satellite and aerial
imagery with a Qt map workspace: multi-model scan, change detection, depth
estimates and GeoJSON / KML / HTML exports. Core detection needs no account
and no server.

%prep
%build

%install
rm -rf %{buildroot}
install -d %{buildroot}/usr/lib/vectorzero %{buildroot}/usr/share/licenses/vectorzero
cp -a %{src_root}/dist/VectorZero/. %{buildroot}/usr/lib/vectorzero/
cp -a %{stage_root}/usr/. %{buildroot}/usr/
install -m 644 %{src_root}/LICENSE %{buildroot}/usr/share/licenses/vectorzero/LICENSE

%files
%license /usr/share/licenses/vectorzero/LICENSE
/usr/lib/vectorzero
/usr/bin/vectorzero
/usr/bin/v0gis
/usr/share/applications/org.vectorzero.V0GIS.desktop
/usr/share/metainfo/org.vectorzero.V0GIS.metainfo.xml
/usr/share/icons/hicolor/scalable/apps/org.vectorzero.V0GIS.svg
/usr/share/icons/hicolor/512x512/apps/org.vectorzero.V0GIS.png

%changelog
* %(date -u '+%a %b %d %Y') VectorZero contributors <noreply@users.noreply.github.com> - %{app_version}-%{app_release}
- Release %{app_version}. See https://github.com/xilya0x/VectorZero/releases
