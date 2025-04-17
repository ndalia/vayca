import { useState } from "react";
import { Link } from "wouter";
import { 
  Heart, 
  MessageCircle, 
  Share2, 
  Bookmark, 
  MoreHorizontal,
  MapPin 
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

interface SocialPostProps {
  id: number;
  user: {
    id: number;
    name: string;
    username: string;
    profileImage: string;
  };
  images: string[];
  location?: string;
  caption: string;
  likesCount: number;
  commentsCount: number;
  createdAt: string;
  tags?: string[];
  className?: string;
}

export function SocialPost({
  id,
  user,
  images,
  location,
  caption,
  likesCount,
  commentsCount,
  createdAt,
  tags,
  className,
}: SocialPostProps) {
  const [liked, setLiked] = useState(false);
  const [bookmarked, setBookmarked] = useState(false);
  const [currentImageIndex, setCurrentImageIndex] = useState(0);

  const formattedDate = new Date(createdAt).toLocaleDateString('en-US', {
    month: 'long',
    day: 'numeric',
  });

  const toggleLike = () => {
    setLiked(!liked);
  };

  const toggleBookmark = () => {
    setBookmarked(!bookmarked);
  };

  const nextImage = () => {
    if (currentImageIndex < images.length - 1) {
      setCurrentImageIndex(currentImageIndex + 1);
    }
  };

  const prevImage = () => {
    if (currentImageIndex > 0) {
      setCurrentImageIndex(currentImageIndex - 1);
    }
  };

  return (
    <div className={cn("bg-white border border-gray-200 rounded-lg overflow-hidden mb-4", className)}>
      {/* Post Header */}
      <div className="flex items-center justify-between p-4">
        <div className="flex items-center space-x-3">
          <Link href={`/profile/${user.id}`}>
            <a>
              <Avatar className="h-10 w-10">
                <AvatarImage src={user.profileImage} alt={user.name} />
                <AvatarFallback>{user.name.charAt(0)}</AvatarFallback>
              </Avatar>
            </a>
          </Link>
          <div>
            <Link href={`/profile/${user.id}`}>
              <a className="font-medium text-gray-900">{user.name}</a>
            </Link>
            <div className="flex items-center space-x-1">
              {location && (
                <div className="flex items-center text-xs text-gray-500">
                  <MapPin className="h-3 w-3 mr-0.5" />
                  <span>{location}</span>
                </div>
              )}
            </div>
          </div>
        </div>
        <Button variant="ghost" size="icon">
          <MoreHorizontal className="h-5 w-5" />
        </Button>
      </div>

      {/* Post Image */}
      <div className="relative">
        <Link href={`/itinerary/${id}`}>
          <a className="block relative h-96 overflow-hidden">
            <img
              src={images[currentImageIndex]}
              alt={`Travel post image ${currentImageIndex + 1}`}
              className="w-full h-full object-cover"
            />
            {images.length > 1 && (
              <div className="absolute bottom-2 left-0 right-0 flex justify-center space-x-1">
                {images.map((_, index) => (
                  <span
                    key={index}
                    className={cn(
                      "h-1.5 rounded-full",
                      index === currentImageIndex
                        ? "w-4 bg-white"
                        : "w-1.5 bg-white/60"
                    )}
                  />
                ))}
              </div>
            )}
          </a>
        </Link>

        {/* Image Navigation */}
        {images.length > 1 && (
          <>
            {currentImageIndex > 0 && (
              <button
                onClick={prevImage}
                className="absolute left-3 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-black/30 text-white"
              >
                <span className="sr-only">Previous</span>
                <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
                </svg>
              </button>
            )}
            
            {currentImageIndex < images.length - 1 && (
              <button
                onClick={nextImage}
                className="absolute right-3 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-black/30 text-white"
              >
                <span className="sr-only">Next</span>
                <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
                </svg>
              </button>
            )}
          </>
        )}
      </div>

      {/* Post Actions */}
      <div className="p-4">
        <div className="flex justify-between mb-3">
          <div className="flex space-x-4">
            <Button 
              variant="ghost" 
              size="icon" 
              onClick={toggleLike}
              className={liked ? "text-red-500" : "text-gray-500"}
            >
              <Heart className={cn("h-6 w-6", liked && "fill-current")} />
            </Button>
            <Link href={`/itinerary/${id}/comments`}>
              <Button variant="ghost" size="icon" className="text-gray-500">
                <MessageCircle className="h-6 w-6" />
              </Button>
            </Link>
            <Button variant="ghost" size="icon" className="text-gray-500">
              <Share2 className="h-6 w-6" />
            </Button>
          </div>
          <Button 
            variant="ghost" 
            size="icon" 
            onClick={toggleBookmark}
            className={bookmarked ? "text-primary" : "text-gray-500"}
          >
            <Bookmark className={cn("h-6 w-6", bookmarked && "fill-current")} />
          </Button>
        </div>

        {/* Likes */}
        <p className="font-medium text-sm mb-2">
          {liked ? likesCount + 1 : likesCount} likes
        </p>

        {/* Caption */}
        <div className="space-y-2">
          <p className="text-sm">
            <Link href={`/profile/${user.id}`}>
              <a className="font-medium mr-2">{user.username}</a>
            </Link>
            {caption}
          </p>
          
          {/* Tags */}
          {tags && tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {tags.map(tag => (
                <Badge key={tag} variant="outline" className="text-xs bg-gray-50">
                  #{tag}
                </Badge>
              ))}
            </div>
          )}
          
          {/* Comments */}
          {commentsCount > 0 && (
            <Link href={`/itinerary/${id}/comments`}>
              <a className="text-sm text-gray-500">
                View all {commentsCount} comments
              </a>
            </Link>
          )}
          
          {/* Date */}
          <p className="text-xs text-gray-400 uppercase">
            {formattedDate}
          </p>
        </div>
      </div>
    </div>
  );
}