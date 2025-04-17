import { useState } from "react";
import { Link } from "wouter";
import { 
  Heart, 
  MessageCircle, 
  Share2, 
  Bookmark, 
  MoreHorizontal,
  MapPin,
  Calendar,
  Clock,
  Users,
  Tag
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

interface ItineraryPostProps {
  id: number;
  user: {
    id: number;
    name: string;
    username: string;
    profileImage: string;
  };
  title: string;
  destination: string;
  duration: string;
  images: string[];
  description: string;
  likesCount: number;
  commentsCount: number;
  createdAt: string;
  tags?: string[];
  difficulty?: "Easy" | "Moderate" | "Challenging";
  tripType?: string;
  budget?: string;
  className?: string;
}

export function ItineraryPost({
  id,
  user,
  title,
  destination,
  duration,
  images,
  description,
  likesCount,
  commentsCount,
  createdAt,
  tags,
  difficulty,
  tripType,
  budget,
  className,
}: ItineraryPostProps) {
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
      {/* Post Header with Title */}
      <div className="p-4 pb-2">
        <div className="flex items-center justify-between mb-2">
          <div className="flex items-center space-x-3">
            <Link href={`/profile/${user.id}`}>
              <Avatar className="h-8 w-8">
                <AvatarImage src={user.profileImage} alt={user.name} />
                <AvatarFallback>{user.name.charAt(0)}</AvatarFallback>
              </Avatar>
            </Link>
            <div>
              <Link href={`/profile/${user.id}`}>
                <span className="text-sm font-medium text-gray-900">{user.name}</span>
              </Link>
            </div>
          </div>
          <Button variant="ghost" size="icon" className="h-8 w-8">
            <MoreHorizontal className="h-4 w-4" />
          </Button>
        </div>
        
        {/* Itinerary Title and Destination */}
        <div>
          <h3 className="text-lg font-semibold">{title}</h3>
          <div className="flex items-center text-sm text-gray-500 mt-1">
            <MapPin className="h-3.5 w-3.5 mr-1 flex-shrink-0" />
            <span>{destination}</span>
          </div>
        </div>
      </div>

      {/* Itinerary Card with Daily Plan Preview */}
      <div className="px-4 pb-3">
        <div className="rounded-lg border bg-card text-card-foreground mb-4">
          <div className="flex flex-col">
            <div className="flex items-center gap-2 px-4 pt-4 pb-2">
              <Calendar className="h-4 w-4 text-primary" />
              <div className="font-medium">Day 1</div>
            </div>
            <div className="px-4 pb-2 text-sm">
              <div className="space-y-1 border-l-2 border-dashed border-muted-foreground/20 pl-3 ml-1 pt-2">
                <div className="flex items-center gap-2">
                  <div className="h-2 w-2 rounded-full bg-primary"></div>
                  <span className="text-xs font-medium text-muted-foreground">9:00 AM</span>
                  <span>Visit the Eiffel Tower</span>
                </div>
                <div className="flex items-center gap-2">
                  <div className="h-2 w-2 rounded-full bg-primary"></div>
                  <span className="text-xs font-medium text-muted-foreground">12:00 PM</span>
                  <span>Lunch at Le Comptoir</span>
                </div>
                <div className="flex items-center gap-2">
                  <div className="h-2 w-2 rounded-full bg-primary"></div>
                  <span className="text-xs font-medium text-muted-foreground">2:00 PM</span>
                  <span>Louvre Museum tour</span>
                </div>
              </div>
            </div>
            <div className="px-4 pb-4 pt-2">
              <div className="text-xs text-muted-foreground">+ 2 more days</div>
            </div>
          </div>
        </div>
      </div>

      {/* Itinerary Features */}
      <div className="px-4 pb-3 flex flex-wrap gap-2">
        <Badge variant="outline" className="bg-blue-50 text-blue-700 border-blue-200">
          <Calendar className="h-3 w-3 mr-1" />
          {duration}
        </Badge>
        
        {difficulty && (
          <Badge variant="outline" className="bg-green-50 text-green-700 border-green-200">
            <Users className="h-3 w-3 mr-1" />
            {difficulty}
          </Badge>
        )}
        
        {budget && (
          <Badge variant="outline" className="bg-amber-50 text-amber-700 border-amber-200">
            <Tag className="h-3 w-3 mr-1" />
            {budget}
          </Badge>
        )}
        
        {tripType && (
          <Badge variant="outline" className="bg-purple-50 text-purple-700 border-purple-200">
            {tripType}
          </Badge>
        )}
      </div>

      {/* Image Preview (Smaller and Optional) */}
      {images && images.length > 0 && (
        <div className="px-4 pb-3">
          <div className="flex space-x-2 h-20 overflow-x-auto">
            {images.map((image, index) => (
              <div 
                key={index} 
                className="h-full w-24 flex-shrink-0 cursor-pointer rounded-md overflow-hidden"
                onClick={() => setCurrentImageIndex(index)}
              >
                <img 
                  src={image} 
                  alt={`Preview ${index + 1}`} 
                  className={cn(
                    "h-full w-full object-cover", 
                    currentImageIndex === index && "ring-2 ring-primary"
                  )}
                />
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Description Preview */}
      <div className="px-4 pb-3">
        <p className="text-sm text-gray-700 line-clamp-2">
          {description}
        </p>
        <Link href={`/itinerary/${id}`}>
          <span className="text-xs font-medium text-primary">Read more</span>
        </Link>
      </div>

      {/* Tags */}
      {tags && tags.length > 0 && (
        <div className="px-4 pb-3">
          <div className="flex flex-wrap gap-1">
            {tags.map(tag => (
              <Badge key={tag} variant="secondary" className="text-xs">
                #{tag}
              </Badge>
            ))}
          </div>
        </div>
      )}

      {/* Interaction Bar */}
      <div className="px-4 py-3 border-t border-gray-100 flex items-center justify-between">
        <div className="flex items-center space-x-4">
          <button 
            onClick={toggleLike}
            className={cn(
              "flex items-center space-x-1",
              liked ? "text-red-500" : "text-gray-500"
            )}
          >
            <Heart className={cn("h-5 w-5", liked && "fill-current")} />
            <span className="text-xs font-medium">{liked ? likesCount + 1 : likesCount}</span>
          </button>
          
          <Link href={`/itinerary/${id}/comments`}>
            <button className="flex items-center space-x-1 text-gray-500">
              <MessageCircle className="h-5 w-5" />
              <span className="text-xs font-medium">{commentsCount}</span>
            </button>
          </Link>
        </div>
        
        <div className="flex items-center space-x-2">
          <Button 
            variant="ghost" 
            size="icon" 
            onClick={toggleBookmark}
            className={cn("h-8 w-8", bookmarked ? "text-primary" : "text-gray-500")}
          >
            <Bookmark className={cn("h-5 w-5", bookmarked && "fill-current")} />
          </Button>
          
          <Button 
            variant="ghost" 
            size="icon"
            className="h-8 w-8 text-gray-500"
          >
            <Share2 className="h-5 w-5" />
          </Button>
        </div>
      </div>

      {/* View full itinerary button */}
      <div className="px-4 pb-4">
        <Link href={`/itinerary/${id}`}>
          <Button 
            variant="default" 
            size="sm" 
            className="w-full"
          >
            View Complete Itinerary
          </Button>
        </Link>
      </div>
    </div>
  );
}