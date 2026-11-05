// Unpacking: a zip or tar.bz2 into its place. A folder item (python\, a model folder) is unpacked beside its
// target as <target>.new and swapped in with two renames, so a power cut leaves either the old or the new, never
// half of one. The program files go straight into the root (they are many small files, each overwritten whole).
package main

import (
	"archive/tar"
	"archive/zip"
	"compress/bzip2"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"strings"
)

// stripTop removes the first n path components; "" when nothing is left.
func stripTop(name string, n int) string {
	name = strings.TrimPrefix(path.Clean("/"+name), "/")
	for i := 0; i < n; i++ {
		j := strings.Index(name, "/")
		if j < 0 {
			return ""
		}
		name = name[j+1:]
	}
	return name
}

func safeJoin(dest, name string) (string, error) {
	if name == "" || strings.Contains(name, "..") || path.IsAbs(name) || strings.ContainsAny(name, ":\\") {
		return "", fmt.Errorf("压缩包里有不正常的路径：%s", name)
	}
	return filepath.Join(dest, filepath.FromSlash(name)), nil
}

func writeFile(target string, r io.Reader, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return err
	}
	f, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	if _, err := io.Copy(f, r); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

func unpackZip(archive, dest string, strip int) error {
	z, err := zip.OpenReader(archive)
	if err != nil {
		return fmt.Errorf("压缩包打不开：%w", err)
	}
	defer z.Close()
	for _, f := range z.File {
		if strings.Contains(f.Name, "..") {
			return fmt.Errorf("压缩包里有不正常的路径：%s", f.Name)
		}
		name := stripTop(f.Name, strip)
		if name == "" {
			continue
		}
		target, err := safeJoin(dest, name)
		if err != nil {
			return err
		}
		if f.FileInfo().IsDir() {
			if err := os.MkdirAll(target, 0o755); err != nil {
				return err
			}
			continue
		}
		rc, err := f.Open()
		if err != nil {
			return err
		}
		err = writeFile(target, rc, 0o644)
		rc.Close()
		if err != nil {
			return err
		}
	}
	return nil
}

func unpackTarBz2(archive, dest string, strip int) error {
	f, err := os.Open(archive)
	if err != nil {
		return err
	}
	defer f.Close()
	tr := tar.NewReader(bzip2.NewReader(f))
	for {
		h, err := tr.Next()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return fmt.Errorf("压缩包读不了：%w", err)
		}
		if strings.Contains(h.Name, "..") {
			return fmt.Errorf("压缩包里有不正常的路径：%s", h.Name)
		}
		name := stripTop(h.Name, strip)
		if name == "" {
			continue
		}
		target, err := safeJoin(dest, name)
		if err != nil {
			return err
		}
		switch h.Typeflag {
		case tar.TypeDir:
			if err := os.MkdirAll(target, 0o755); err != nil {
				return err
			}
		case tar.TypeReg:
			if err := writeFile(target, tr, 0o644); err != nil {
				return err
			}
		}
	}
}

// Install: the archive goes where the item says. A folder target is built as <target>.new and swapped in.
func Install(root string, it *Item, archive string) error {
	to := it.UnpackTo
	if to == "" || to == "." {
		return unpackArchive(it.Kind, archive, root, it.StripTop)
	}
	target := filepath.Join(root, filepath.FromSlash(to))
	fresh := target + ".new"
	old := target + ".old"
	os.RemoveAll(fresh)
	if err := unpackArchive(it.Kind, archive, fresh, it.StripTop); err != nil {
		os.RemoveAll(fresh)
		return err
	}
	os.RemoveAll(old)
	if _, err := os.Stat(target); err == nil {
		if err := os.Rename(target, old); err != nil {
			return fmt.Errorf("换不下旧的 %s（是不是还在运行？）：%w", to, err)
		}
	}
	if err := os.Rename(fresh, target); err != nil {
		os.Rename(old, target)
		return err
	}
	os.RemoveAll(old)
	return nil
}

func unpackArchive(kind, archive, dest string, strip int) error {
	switch kind {
	case KindTarBz:
		return unpackTarBz2(archive, dest, strip)
	default:
		return unpackZip(archive, dest, strip)
	}
}
