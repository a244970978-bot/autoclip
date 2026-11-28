#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <ImageIO/ImageIO.h>
static NSArray *point(VNRecognizedPoint *p){ return @[@(p.location.x), @(1-p.location.y)]; }
int main(int argc,const char**argv){@autoreleasepool{for(int i=1;i<argc;i++){@autoreleasepool{
 NSURL *url=[NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[i]]];
 CGImageSourceRef src=CGImageSourceCreateWithURL((__bridge CFURLRef)url,NULL); if(!src)return 2;
 CGImageRef img=CGImageSourceCreateImageAtIndex(src,0,NULL);CFRelease(src);if(!img)return 3;
 VNImageRequestHandler *h=[[VNImageRequestHandler alloc]initWithCGImage:img options:@{}];
 VNDetectFaceRectanglesRequest *faces=[VNDetectFaceRectanglesRequest new];
 VNDetectHumanBodyPoseRequest *poses=[VNDetectHumanBodyPoseRequest new];
 NSError *err=nil;BOOL ok=[h performRequests:@[faces,poses] error:&err];CGImageRelease(img);
 NSMutableArray *F=[NSMutableArray array],*B=[NSMutableArray array],*U=[NSMutableArray array];
 if(ok){
 for(VNFaceObservation *f in faces.results){CGRect r=f.boundingBox;if(f.confidence>=.65)[F addObject:@[@(CGRectGetMidX(r)),@(1-CGRectGetMidY(r)),@(r.size.width),@(r.size.height)]];}
 for(VNHumanBodyPoseObservation *body in poses.results){
 VNRecognizedPoint *nose=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameNose error:nil];
 VNRecognizedPoint *lh=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameLeftHip error:nil];
 VNRecognizedPoint *rh=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameRightHip error:nil];
 VNRecognizedPoint *l=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameLeftShoulder error:nil];VNRecognizedPoint *r=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameRightShoulder error:nil];if(l.confidence>.25 && r.confidence>.25)[B addObject:@[@((l.location.x+r.location.x)/2),@(1-(l.location.y+r.location.y)/2),@(fabs(l.location.x-r.location.x))]];
 // All five joints must come from ONE skeleton. Preserve the old shoulders field for group shots.
 if(nose.confidence>=.5 && l.confidence>=.45 && r.confidence>=.45 && lh.confidence>=.45 && rh.confidence>=.45)
     [U addObject:@[point(nose),point(l),point(r),point(lh),point(rh)]];
 }
 }
 NSData *d=[NSJSONSerialization dataWithJSONObject:@{@"ok":@(ok),@"faces":F,@"shoulders":B,@"upper_bodies":U} options:0 error:nil];fwrite(d.bytes,1,d.length,stdout);putchar('\n');
}}}return 0;}
