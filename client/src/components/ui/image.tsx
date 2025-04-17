import { useState } from "react";
import { cn } from "@/lib/utils";

interface ImageProps extends React.ImgHTMLAttributes<HTMLImageElement> {
  fallback?: string;
  aspectRatio?: "square" | "video" | "wide" | "auto";
  overlay?: React.ReactNode;
}

export function Image({
  src,
  alt,
  className,
  fallback = "https://images.unsplash.com/photo-1563197527-b5624017a79a?ixlib=rb-1.2.1&auto=format&fit=crop&w=600&q=80",
  aspectRatio = "auto",
  overlay,
  ...props
}: ImageProps) {
  const [error, setError] = useState(false);

  const aspectRatioClass = {
    square: "aspect-square",
    video: "aspect-video",
    wide: "aspect-[21/9]",
    auto: ""
  }[aspectRatio];

  return (
    <div className={cn("relative overflow-hidden", aspectRatioClass, className)}>
      <img
        src={error ? fallback : src}
        alt={alt}
        className="h-full w-full object-cover transition-all hover:scale-105"
        onError={() => setError(true)}
        loading="lazy"
        {...props}
      />
      {overlay && (
        <div className="absolute inset-0 bg-black bg-opacity-30 flex items-center justify-center">
          {overlay}
        </div>
      )}
    </div>
  );
}
